"""Production-mode hardware tests (real boards, real Wi-Fi). Uses the real gateway code.

  pause     automatic. Batch of 20, production faster than inspection (queue fills a bit),
            pause after 4 s for 5 s, resume, run to completion. Checks: A makes no new part and B gets
            no new job while Paused, the queue is kept, the batch then completes with full counts.
  unplug_a  start a long batch, then the PERSON unplugs station A's USB cable and plugs it back.
  unplug_b  same, unplugging station B's USB cable (= B loses power).
  wifi      same, the PERSON switches the Windows mobile hotspot OFF, then ON again.

For the three fault tests the script: waits for Fault -> waits until both devices send heartbeats
again -> operator stop (clears the Fault) -> runs a short recovery batch of 5 parts.
All times are on the gateway PC's monotonic clock, in one log. Recovery times are appended to
results/production_recovery.csv. Nothing is estimated: a time that was not observed stays empty.

Run from the repo root (station B's USB must be plugged into this PC so its debug text is logged):
  python bench/prod_fault_test.py --scenario pause
  python bench/prod_fault_test.py --scenario unplug_a
"""
import argparse
import asyncio
import csv
import os
import subprocess
import sys
from datetime import datetime

from hwtap import ROOT, MemLog, SerialTap, HotspotWatch, git_info, first, dump
from s7gw.config import Config
from s7gw.core import Gateway, IDLE, RUNNING, PAUSED, FAULT
from s7gw.ids import IdAllocator
from s7gw.links import SerialLink, TcpLink

ACTION = {
    "unplug_a": "UNPLUG station A's USB cable (COM6). Wait about 10 s. Plug it back in.",
    "unplug_b": "UNPLUG station B's USB cable (COM5). Wait about 10 s. Plug it back in.",
    "wifi": "Switch the Windows Mobile hotspot OFF. Wait about 10 s. Switch it ON again.",
}


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--scenario", required=True, choices=["pause", "unplug_a", "unplug_b", "wifi"])
    p.add_argument("--serial", default="COM6", help="station A")
    p.add_argument("--b-serial", default="COM5", help="station B debug text")
    p.add_argument("--b-host", default="station-b.local")
    p.add_argument("--b-port", type=int, default=5000)
    p.add_argument("--N", type=int, default=7)
    p.add_argument("--K", type=int, default=3)
    p.add_argument("--wait-min", type=float, default=20, help="how long to wait for the person (minutes)")
    return p.parse_args()


def is_msg(link, typ):
    return lambda r: r["link"] == link and r["dir"] == "rx" and isinstance(r.get("msg"), dict) and r["msg"].get("type") == typ


def is_evt(link, event):
    return lambda r: r["link"] == link and r["dir"] == "evt" and r.get("event") == event and not r.get("first")


def is_state(new):
    return lambda r: r["link"] == "gw" and r.get("event") == "state" and r.get("new") == new


async def wait_for(cond, timeout_s, step=0.05):
    end = asyncio.get_running_loop().time() + timeout_s
    while not cond():
        if asyncio.get_running_loop().time() > end:
            return False
        await asyncio.sleep(step)
    return True


async def run_pause(gw, log, a):
    target, cycle, inspect = 20, 300, 600
    checks = []

    def check(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        log.write("test", "evt", event="check", name=name, ok=bool(ok), detail=detail)
        log.say(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")

    await gw.start_batch(target, cycle, inspect, a.N, a.K)
    await asyncio.sleep(4.0)
    t_pause_cmd = log.now()
    await gw.pause()
    t_a_confirmed = log.now()  # A has answered 'done' to pause (or did not need it)
    q0, p0, i0 = gw.queue.qsize(), gw.produced, gw.inspected
    depths = set()
    for _ in range(50):  # hold the pause for 5 s, watching the queue
        depths.add(gw.queue.qsize())
        await asyncio.sleep(0.1)
    q1, p1, i1 = gw.queue.qsize(), gw.produced, gw.inspected
    t_resume_cmd = log.now()
    await gw.resume()
    done = await wait_for(lambda: gw.batch_done.is_set(), 120)
    recs = log.recs

    t_paused = first(recs, is_state(PAUSED), after=t_pause_cmd - 0.001)
    t_running = first(recs, is_state(RUNNING), after=t_resume_cmd)
    check("states", t_paused is not None and t_running is not None,
          f"Running -> Paused at t={t_paused}, Paused -> Running at t={t_running}")
    # serial is in order, so a part that A sends after its 'done' for pause can only be a resend
    seen, new_during = set(), []
    for r in recs:
        if is_msg("serial", "part")(r):
            j = r["msg"]["job_id"]
            if j not in seen and t_a_confirmed < r["t"] < t_resume_cmd:
                new_during.append(j)
            seen.add(j)
    check("A makes no new part while paused", not new_during and p0 == p1,
          f"new job_ids from A during pause: {new_during}; produced {p0} -> {p1}")
    jobs_to_b = [r["msg"]["job_id"] for r in recs if r["link"] == "tcp" and r["dir"] == "tx"
                 and r.get("msg", {}).get("type") == "job" and t_paused < r["t"] < t_running]
    check("B gets no new job while paused", not jobs_to_b, f"jobs sent to B during pause: {jobs_to_b}")
    check("queue kept while paused", len(depths) == 1 and q0 == q1,
          f"queue depth during pause: {sorted(depths)} (capacity {gw.cfg.queue_capacity}); "
          f"inspected {i0} -> {i1} (the job already at B may finish)")
    b = gw.status()["batch"]
    check("batch completes after resume", done and gw.state == IDLE and b["inspected"] == target == b["accepted"] + b["rejected"],
          f"state={gw.state} {b}")
    v = subprocess.run([sys.executable, os.path.join(ROOT, "bench", "verify_run.py"), log.path],
                       capture_output=True, text=True)
    check("verify_run.py", v.returncode == 0, v.stdout.strip().replace("\n", " | "))
    return all(c["ok"] for c in checks), {"checks": checks, "batch": b, "settings":
                                         {"target": target, "cycle_ms": cycle, "inspect_ms": inspect, "pause_hold_s": 5.0}}


async def run_fault(gw, log, a):
    sc = a.scenario
    cycle, inspect = 500, 300
    await gw.start_batch(2000, cycle, inspect, a.N, a.K)
    t_start = log.now()
    log.say(f">>> READY. Batch is running. PERSON: {ACTION[sc]}")
    if not await wait_for(lambda: gw.state == FAULT, a.wait_min * 60, 0.02):
        log.say("no Fault seen in time: stopping, nothing recorded")
        await gw.stop()
        return False, {"error": "no fault observed"}
    log.say(f"Fault seen ({gw.fault_reason}). Waiting for both devices to come back ...")
    if not await wait_for(lambda: gw.a.healthy() and gw.b.healthy(), a.wait_min * 60):
        log.say("devices did not come back in time")
        return False, {"error": "no reconnect observed", "fault_reason": gw.fault_reason}
    fault_reason = gw.fault_reason
    t_healthy = log.now()
    log.say("both devices back. Operator stop (clears the Fault), then a 5-part recovery batch")
    note = await gw.stop()
    t_restart = log.now()
    await gw.start_batch(5, 300, 200, a.N, a.K)
    base2 = gw.job_base
    done = await wait_for(lambda: gw.batch_done.is_set(), 60)
    b2 = gw.status()["batch"]
    rec_ok = done and gw.state == IDLE and b2["inspected"] == 5

    recs = log.recs
    t_fault = first(recs, is_state(FAULT), after=t_start)
    if sc == "unplug_a":
        t_int = first(recs, is_evt("serial", "port_lost"), after=t_start)
        t_restore = first(recs, is_evt("serial", "port_open"), after=t_int) if t_int else None
        hb_link = "serial"
    elif sc == "unplug_b":
        t_int = first(recs, is_evt("b_serial", "port_lost"), after=t_start)
        t_restore = first(recs, is_evt("b_serial", "port_open"), after=t_int) if t_int else None
        hb_link = "tcp"
    else:
        # Note: HotspotWatch polls every 50 ms, and Windows may close B's TCP connection slightly
        # BEFORE the poll sees the address vanish, so detect_s can come out a few ms negative.
        t_int = first(recs, is_evt("hotspot", "down"), after=t_start)
        t_restore = first(recs, is_evt("hotspot", "up"), after=t_int) if t_int else None
        hb_link = "tcp"
    t_last_hb = max((r["t"] for r in recs if is_msg(hb_link, "hb")(r) and r["t"] < (t_fault or 0)), default=None)
    t_ready = first(recs, is_msg(hb_link, "hb"), after=t_restore) if t_restore else None
    t_tcp = first(recs, lambda r: r["link"] == "tcp" and r.get("event") == "connected", after=t_restore) if t_restore else None
    t_first_res = first(recs, lambda r: is_msg("tcp", "result")(r) and r["msg"].get("job_id", 0) > base2, after=t_restart)
    not_counted = [r.get("job_id") for r in recs if r.get("event") in ("result_not_counted", "old_batch_result_dropped")]
    ignored = [r["msg"].get("job_id") for r in recs if str(r.get("event", "")).startswith("stale_or_duplicate")
               and isinstance(r.get("msg"), dict)]

    def d(x, y):
        return round(x - y, 3) if x is not None and y is not None else None

    times = {
        "t_interrupt": t_int, "t_last_hb_before_fault": t_last_hb, "t_fault": t_fault, "t_restore": t_restore,
        "t_tcp_connected": t_tcp, "t_first_hb_after_restore": t_ready, "t_both_healthy": t_healthy,
        "t_operator_stop": t_restart, "t_first_result_recovery_batch": t_first_res}
    m = {
        "detect_s": d(t_fault, t_int),                    # interruption -> Fault
        "detect_from_last_hb_s": d(t_fault, t_last_hb),   # last good heartbeat -> Fault
        "outage_s": d(t_restore, t_int),                  # how long the PERSON kept it unplugged/off
        "reconnect_s": d(t_ready, t_restore),             # device back -> first correct heartbeat
        "total_s": d(t_ready, t_int),                     # interruption -> first correct response after reconnect
        "back_in_production_s": d(t_first_res, t_restore),  # device back -> first PASS/FAIL of new batch
    }
    summary = {"fault_reason": fault_reason, "stop_note": note, "times": times, "measured": m,
               "recovery_batch": b2, "recovery_batch_ok": rec_ok,
               "results_not_counted_job_ids": not_counted, "ignored_stale_or_duplicate_job_ids": ignored,
               "settings": {"cycle_ms": cycle, "inspect_ms": inspect}}
    log.say("MEASURED: " + dump(m))
    ok = rec_ok and None not in (t_int, t_fault, t_restore, t_ready)
    if ok:
        path = os.path.join(ROOT, "results", "production_recovery.csv")
        new = not os.path.exists(path)
        gi = git_info()
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["date", "scenario", "firmware_commit", "gateway_commit", "cycle_ms", "inspect_ms",
                            "hb_timeout_s", "serial_retry_s", "tcp_retry_s", "fault_reason", "detect_s",
                            "detect_from_last_hb_s", "outage_s_person", "reconnect_s", "total_s",
                            "back_in_production_s", "recovery_batch_ok", "log_file"])
            w.writerow([datetime.now().isoformat(timespec="seconds"), sc, gi["firmware_commit"], gi["gateway_commit"],
                        cycle, inspect, gw.cfg.hb_timeout_s, gw.cfg.serial_retry_s, gw.cfg.tcp_retry_s, fault_reason,
                        m["detect_s"], m["detect_from_last_hb_s"], m["outage_s"], m["reconnect_s"], m["total_s"],
                        m["back_in_production_s"], rec_ok, os.path.relpath(log.path, ROOT).replace("\\", "/")])
        log.say(f"row appended to {path}")
    return ok, summary


async def main():
    a = parse_args()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(ROOT, "results", "logs", f"{stamp}_prod_{a.scenario}.jsonl")
    log = MemLog(path)
    log.path = path
    cfg = Config()
    gw = Gateway(cfg, log, IdAllocator(os.path.join(ROOT, "gateway", "state", "ids.json")))
    log.write("gw", "evt", event="run_config", args=vars(a), cfg=cfg.__dict__, git=git_info())
    log.say(f"log file: {path}")
    tap = SerialTap(a.b_serial, log).start()
    hs = HotspotWatch(log).start()
    gw.a.link = SerialLink(a.serial, cfg.serial_baud, log, gw.a.on_msg, gw.a.link_down, retry_s=cfg.serial_retry_s)
    gw.b.link = TcpLink(a.b_host, a.b_port, log, gw.b.on_msg, gw.b.link_down, retry_s=cfg.tcp_retry_s)
    await gw.a.link.start()
    await gw.b.link.start()
    bg = [asyncio.create_task(gw.monitor()), asyncio.create_task(gw.dispatcher())]

    async def ticker():
        while True:
            await asyncio.sleep(2.0)
            s = gw.status()
            b = s["batch"]
            log.say(f"{s['state']:7} produced={b['produced']} inspected={b['inspected']} PASS={b['accepted']} "
                    f"FAIL={b['rejected']} queue={s['queue']['depth']}/{s['queue']['capacity']} "
                    f"A_hb={s['a']['hb_age_ms']}ms B_hb={s['b']['hb_age_ms']}ms")
    bg.append(asyncio.create_task(ticker()))
    ok, summary = False, {}
    try:
        log.say("waiting for A (serial) and B (Wi-Fi TCP) heartbeats ...")
        await gw.wait_healthy(30)
        if a.scenario == "pause":
            ok, summary = await run_pause(gw, log, a)
        else:
            ok, summary = await run_fault(gw, log, a)
    except Exception as e:
        log.say(f"ERROR: {type(e).__name__}: {e}")
        summary["error"] = f"{type(e).__name__}: {e}"
    finally:
        log.write("test", "evt", event="summary", ok=ok, **summary)
        with open(path.replace(".jsonl", "_summary.json"), "w", encoding="utf-8") as f:
            f.write(dump({"scenario": a.scenario, "ok": ok, **summary}))
        log.say(f"TEST {'OK' if ok else 'NOT OK'}: {a.scenario}")
        for t in bg:
            t.cancel()
        gw.a.link.stop()
        gw.b.link.stop()
        tap.stop()
        hs.stop()
        await asyncio.gather(*bg, gw.b.link._task, return_exceptions=True)
        log.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
