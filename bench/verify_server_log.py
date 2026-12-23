"""Check a gateway SERVER log (results/logs/<time>_gateway.jsonl from python -m s7gw.server).

  python bench/verify_server_log.py results/logs/<time>_gateway.jsonl [--json out.json]

For every batch in the log it checks:
  1. every job_id of the batch has exactly one PASS/FAIL result from B (none missing, none extra)
  2. the verdict matches the rule (part_id + K) mod N == 0 -> FAIL, using the N and K that B echoed
     (this recomputation is only a CHECK of B's answer; the real verdict is computed on B)
  3. B echoed the N and K the batch was started with
  4. accepted + rejected == inspected == target, and they equal the batch_complete event
  5. each job has delivery, acceptance and completion events, with no retry and no ack timeout
  6. while the state was Paused: no job was sent to B, and no new part was accepted from A
Exit code 0 = all checks passed."""
import json
import re
import sys

START = re.compile(r"BATCH START target=(\d+) cycle=(\d+)ms inspect=(\d+)ms N=(\d+) K=(\d+) job_ids (\d+)\.\.(\d+)")


def load(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def main():
    path = sys.argv[1]
    out_path = sys.argv[sys.argv.index("--json") + 1] if "--json" in sys.argv else None
    recs = load(path)
    batches, cur = [], None
    for r in recs:
        txt = r.get("text", "") if r["dir"] == "info" else ""
        m = START.match(txt)
        if m:
            t, cy, ins, N, K, lo, hi = map(int, m.groups())
            cur = {"t0": r["t"], "target": t, "cycle_ms": cy, "inspect_ms": ins, "N": N, "K": K,
                   "lo": lo, "hi": hi, "results": {}, "dup_results": 0, "t1": None, "complete": None,
                   "ev": {}, "tx_jobs": [], "parts": {}, "state": [], "a_tx": {}, "a_done": {}}
            batches.append(cur)
            continue
        if cur is None:
            continue
        if r["link"] == "gw" and r.get("event") == "batch_complete":
            cur["complete"] = {k: r[k] for k in ("target", "inspected", "accepted", "rejected")}
            cur["t1"] = r["t"]
        if r["link"] == "gw" and r.get("event") == "state":
            cur["state"].append((r["t"], r["new"]))
        if r["link"] == "gw" and r["dir"] == "evt" and r.get("kind") == "job":
            cur["ev"].setdefault(r["id"], []).append((r["event"], r.get("attempt")))
        msg = r.get("msg") or {}
        if r["link"] == "tcp" and r["dir"] == "rx" and msg.get("type") == "result":
            jid = msg.get("job_id")
            if jid in cur["results"]:
                cur["dup_results"] += 1
            cur["results"][jid] = msg
        if r["link"] == "tcp" and r["dir"] == "tx" and msg.get("type") == "job":
            cur["tx_jobs"].append((r["t"], msg["job_id"]))
        if r["link"] == "serial" and r["dir"] == "rx" and msg.get("type") == "part":
            cur["parts"].setdefault(msg["job_id"], r["t"])
        if r["link"] == "serial" and r["dir"] == "tx" and msg.get("type") in ("pause", "resume"):
            cur["a_tx"][msg["cmd_id"]] = (msg["type"], r["t"])
        if r["link"] == "serial" and r["dir"] == "rx" and msg.get("type") == "done":
            cur["a_done"][msg["cmd_id"]] = r["t"]

    all_ok, report = True, []
    for n, b in enumerate(batches, 1):
        checks, fails = [], []

        def chk(name, ok, detail=""):
            checks.append({"check": name, "ok": bool(ok), "detail": detail})
            if not ok:
                fails.append(name)

        ids = set(range(b["lo"], b["hi"] + 1))
        got = set(b["results"])
        chk("one result per job, none missing or extra", got == ids,
            f"{len(got)} results for {len(ids)} jobs; missing={sorted(ids - got)[:5]} extra={sorted(got - ids)[:5]}")
        wrong, rule_bad, rejected_parts = [], 0, []
        for jid, m in sorted(b["results"].items()):
            pid = jid - b["lo"] + 1
            if (m.get("N"), m.get("K")) != (b["N"], b["K"]):
                rule_bad += 1
            want = "FAIL" if (pid + m.get("K", 0)) % max(m.get("N", 1), 1) == 0 else "PASS"
            if m.get("part_id") != pid or m.get("verdict") != want:
                wrong.append(pid)
            if m.get("verdict") == "FAIL":
                rejected_parts.append(pid)
        chk("every verdict matches (part_id + K) mod N == 0", not wrong, f"mismatches: {wrong[:10]}")
        chk("B echoed the N and K the batch started with", rule_bad == 0, f"N={b['N']} K={b['K']}; wrong echoes: {rule_bad}")
        acc = sum(1 for m in b["results"].values() if m.get("verdict") == "PASS")
        rej = len(b["results"]) - acc
        c = b["complete"]
        chk("final counts add up and equal the batch_complete event",
            c is not None and c["inspected"] == c["target"] == b["target"] == acc + rej and (c["accepted"], c["rejected"]) == (acc, rej),
            f"from results: accepted={acc} rejected={rej}; event: {c}")
        bad_ev = [j for j in ids if [e for e, _ in b["ev"].get(j, [])] != ["delivery", "acceptance", "completion"]
                  or any(a not in (1, None) for _, a in b["ev"].get(j, []))]
        chk("each job: delivery, acceptance, completion once, no retry", not bad_ev, f"odd jobs: {bad_ev[:5]}")
        chk("no duplicate results from B", b["dup_results"] == 0, f"{b['dup_results']} repeated results")
        # pauses
        paused, i, windows = None, 0, []
        for t, st in b["state"]:
            if st == "Paused":
                paused = t
            elif paused is not None:
                windows.append((paused, t))
                paused = None
        for (p0, p1) in windows:
            # Jobs to B: strict, the whole time the gateway is Paused.
            # New parts from A: from A's confirmed pause to the moment the gateway sends 'resume'
            # (on resume A restarts at once, so its first part may arrive just before the gateway says Running).
            pc = [(c, t) for c, (ty, t) in b["a_tx"].items() if ty == "pause" and p0 - 0.01 <= t <= p1]
            rc = [t for c, (ty, t) in b["a_tx"].items() if ty == "resume" and p0 < t <= p1 + 0.01]
            a0 = b["a_done"].get(pc[0][0], p0) if pc else p0
            a1 = min(rc) if rc else p1
            jobs_in = [j for t, j in b["tx_jobs"] if p0 < t < p1]
            parts_in = [j for j, t in b["parts"].items() if a0 < t < a1]
            chk(f"pause {p0:.1f}s-{p1:.1f}s ({p1 - p0:.1f} s): no job sent to B, no new part from A",
                not jobs_in and not parts_in, f"jobs sent: {jobs_in}; new parts: {parts_in}")
        ok = not fails
        all_ok &= ok
        report.append({"batch": n, "target": b["target"], "cycle_ms": b["cycle_ms"], "inspect_ms": b["inspect_ms"],
                       "N": b["N"], "K": b["K"], "job_ids": [b["lo"], b["hi"]], "accepted_PASS": acc, "rejected_FAIL": rej,
                       "rejected_part_ids": rejected_parts, "duration_s": None if b["t1"] is None else round(b["t1"] - b["t0"], 2),
                       "pauses": [[round(a, 2), round(z, 2)] for a, z in windows], "checks": checks, "ok": ok})
        print(f"batch {n}: target={b['target']} cycle={b['cycle_ms']}ms inspect={b['inspect_ms']}ms N={b['N']} K={b['K']}  "
              f"PASS={acc} FAIL={rej}  -> {'OK' if ok else 'PROBLEM'}")
        print(f"   rejected part_ids: {rejected_parts if len(rejected_parts) <= 40 else str(rejected_parts[:40]) + ' ...'}")
        for ck in checks:
            print(f"   [{'ok' if ck['ok'] else 'FAIL'}] {ck['check']}" + ("" if ck["ok"] else f"  <- {ck['detail']}"))
    if not batches:
        print("no batches found in this log")
        all_ok = False
    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump({"log": path, "all_ok": all_ok, "batches": report}, f, indent=1)
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
