"""Duplicate and stale jobs sent to station B over the network (Req. VIII, IX). Real board, real Wi-Fi.
It uses the gateway's own TCP link and Peer code, so the gateway's duplicate/stale filter is tested too.
Station B's USB debug text is recorded in the same log: its 'VERDICT job=...' lines prove how many
times B really inspected each job.

Tests:
  1 set_rule + set_inspect_ms (fresh cmd_ids)  -> accepted, done
  2 normal job J1                              -> ack, then result (completion)
  3 J1 sent AGAIN after it finished            -> B: ack dup:true + the SAME stored result, no new inspection;
                                                  gateway: nobody waits for J1, so both are logged and ignored
  4 J2 sent 3 times while B inspects it        -> 1 accepted ack + 2 dup acks, exactly 1 result, 1 inspection
  5 OLD set_rule cmd_id replayed with other N/K -> ack dup:true, rule NOT changed (next job J3 echoes the old N/K)
  6 late result: B inspects 3 s, gateway gives up after 1 s -> the result that comes later is stale:
                                                  logged and ignored, never delivered as a completion
Run from the repo root, with the gateway NOT running (B serves one TCP client at a time):
  python bench/b_dup_stale_test.py
"""
import argparse
import asyncio
import os
import sys
from datetime import datetime

from hwtap import ROOT, MemLog, SerialTap, git_info, dump
from s7gw.config import Config
from s7gw.core import Gateway, NoCompletion
from s7gw.ids import IdAllocator
from s7gw.links import TcpLink


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--b-host", default="station-b.local")
    p.add_argument("--b-port", type=int, default=5000)
    p.add_argument("--b-serial", default="COM5")
    p.add_argument("--N", type=int, default=7)
    p.add_argument("--K", type=int, default=3)
    a = p.parse_args()
    N, K = a.N, a.K
    path = os.path.join(ROOT, "results", "logs", datetime.now().strftime("%Y%m%d_%H%M%S") + "_b_dup_stale.jsonl")
    log = MemLog(path)
    cfg = Config()
    ids = IdAllocator(os.path.join(ROOT, "gateway", "state", "ids.json"))
    gw = Gateway(cfg, log, ids)  # only the B side is used
    log.write("gw", "evt", event="run_config", args=vars(a), cfg=cfg.__dict__, git=git_info())
    log.say(f"log file: {path}")
    rx = []  # (t, msg) of everything B sent

    def on_msg(m):
        rx.append((log.now(), m))
        gw.b.on_msg(m)
    tap = SerialTap(a.b_serial, log).start()
    gw.b.link = TcpLink(a.b_host, a.b_port, log, on_msg, gw.b.link_down, retry_s=cfg.tcp_retry_s)
    await gw.b.link.start()

    checks = []

    def check(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        log.write("test", "evt", event="check", name=name, ok=bool(ok), detail=detail)
        log.say(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")

    def msgs(typ, key, id_, after=0.0):
        return [(t, m) for t, m in rx if t > after and m.get("type") == typ and m.get(key) == id_]

    def inspections(jid):  # B's own debug log: how many times did B compute a verdict for this job?
        return sum(1 for r in log.recs if r["link"] == "b_serial" and f"VERDICT job={jid} part=" in r.get("text", ""))

    def ignored(what, jid, after=0.0):
        return sum(1 for r in log.recs if r["t"] > after and r.get("event") == f"stale_or_duplicate_{what}"
                   and r.get("msg", {}).get("job_id") == jid)

    async def cmd(type_, cid=None, **f):
        cid = cid if cid is not None else ids.cmd_id()
        ack, done = await gw.b.transact({"v": 1, "type": type_, "cmd_id": cid, **f}, "cmd", cid, completion_timeout=3.0)
        return cid, ack, done

    def job(jid, pid):
        return {"v": 1, "type": "job", "job_id": jid, "part_id": pid}

    ok = False
    try:
        start = asyncio.get_running_loop().time()
        while not gw.b.healthy():
            if asyncio.get_running_loop().time() - start > 30:
                raise TimeoutError("no heartbeat from B in 30 s (hotspot on? B powered? gateway not running?)")
            await asyncio.sleep(0.1)
        log.say("B connected (heartbeat OK)")
        base = ids.job_base(10)
        J1, J2, J3, J4 = base + 1, base + 2, base + 3, base + 4

        # 1
        rule_cid, ack, done = await cmd("set_rule", N=N, K=K)
        check("1 set_rule accepted and applied", ack["status"] == "accepted" and not ack.get("dup") and done.get("result") == "applied",
              f"cmd_id={rule_cid} ack={ack} done={done}")
        _, ack, done = await cmd("set_inspect_ms", ms=500)
        check("1 set_inspect_ms 500 accepted and applied", ack["status"] == "accepted" and done.get("result") == "applied", f"ack={ack}")

        # 2
        _, res = await gw.b.transact(job(J1, 1), "job", J1, completion_timeout=0.5 + cfg.completion_slack_s)
        check("2 normal job: ack then result", res.get("verdict") in ("PASS", "FAIL") and (res["N"], res["K"]) == (N, K),
              f"job {J1}: {res}")
        first_verdict = res["verdict"]

        # 3
        t0 = log.now()
        await gw.b.link.send(job(J1, 1))  # replay of a finished job (stale/duplicate)
        await asyncio.sleep(1.5)
        acks = msgs("ack", "job_id", J1, t0)
        ress = msgs("result", "job_id", J1, t0)
        delay = round(ress[0][0] - t0, 3) if ress else None
        check("3 finished job replayed: B answers dup, same result, no new inspection",
              len(acks) == 1 and acks[0][1].get("dup") is True and len(ress) == 1 and ress[0][1]["verdict"] == first_verdict
              and inspections(J1) == 1,
              f"acks={[m for _, m in acks]} results={[m for _, m in ress]} (came {delay} s after the replay, inspect time is 0.5 s); "
              f"B inspected job {J1} {inspections(J1)} time(s)")
        check("3 gateway ignores the replayed ack and result (nobody is waiting for them)",
              ignored("ack", J1, t0) == 1 and ignored("result", J1, t0) == 1,
              f"ignored acks={ignored('ack', J1, t0)} results={ignored('result', J1, t0)}")

        # 4
        t0 = log.now()
        task = asyncio.create_task(gw.b.transact(job(J2, 2), "job", J2, completion_timeout=0.5 + cfg.completion_slack_s))
        while not msgs("ack", "job_id", J2, t0):
            await asyncio.sleep(0.005)
        await gw.b.link.send(job(J2, 2))  # same id again while B is still inspecting
        await gw.b.link.send(job(J2, 2))
        await task
        await asyncio.sleep(1.0)
        acks = [m for _, m in msgs("ack", "job_id", J2, t0)]
        ress = msgs("result", "job_id", J2, t0)
        check("4 job sent 3x during inspection: 1 accept + 2 dup acks, 1 result, 1 inspection",
              len(acks) == 3 and sum(1 for m in acks if m.get("dup")) == 2 and len(ress) == 1 and inspections(J2) == 1,
              f"acks={acks} results={len(ress)} B inspections={inspections(J2)}")

        # 5
        cid, ack, done = await cmd("set_rule", cid=rule_cid, N=N + 1, K=K + 1)
        _, res = await gw.b.transact(job(J3, 3), "job", J3, completion_timeout=0.5 + cfg.completion_slack_s)
        check("5 old cmd_id replayed with other N/K: dup, rule unchanged",
              ack.get("dup") is True and (res["N"], res["K"]) == (N, K),
              f"replayed cmd_id={cid} with N={N + 1} K={K + 1}: ack={ack}; next job used N={res['N']} K={res['K']}")

        # 6
        await cmd("set_inspect_ms", ms=3000)
        t0 = log.now()
        try:
            await gw.b.transact(job(J4, 4), "job", J4, completion_timeout=1.0)
            gave_up = False
        except NoCompletion:
            gave_up = True
        t_deadline = log.now()
        await asyncio.sleep(3.5)
        ress = msgs("result", "job_id", J4, t0)
        late = round(ress[0][0] - t_deadline, 3) if ress else None
        check("6 late result after the deadline is stale: logged and ignored",
              gave_up and len(ress) == 1 and late is not None and late > 0 and ignored("result", J4, t0) == 1,
              f"gateway gave up at t={t_deadline:.3f}; B's result came {late} s later; ignored={ignored('result', J4, t0)}")
        await cmd("set_inspect_ms", ms=300)

        counts = {j: inspections(j) for j in (J1, J2, J3, J4)}
        check("no job inspected more than once (B serial log)", all(v == 1 for v in counts.values()), str(counts))
        ok = all(c["ok"] for c in checks)
    except Exception as e:
        log.say(f"ERROR: {type(e).__name__}: {e}")
        check("script finished", False, f"{type(e).__name__}: {e}")
    finally:
        log.write("test", "evt", event="summary", ok=ok, checks=checks)
        with open(path.replace(".jsonl", "_summary.json"), "w", encoding="utf-8") as f:
            f.write(dump({"ok": ok, "checks": checks}))
        log.say(f"TEST {'OK' if ok else 'NOT OK'}: {sum(c['ok'] for c in checks)}/{len(checks)} checks passed")
        gw.b.link.stop()
        tap.stop()
        await asyncio.gather(gw.b.link._task, return_exceptions=True)
        log.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
