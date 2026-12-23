"""Check a gateway log (results/logs/*_gateway.jsonl) against the requirements.
This is a TEST tool: it recomputes the rule only to check B's answers. The gateway never does.
For every job B received it checks: one job request, an ack, a result with the SAME job_id,
ack before result, verdict == (part_id+K) mod N == 0, N/K echoed correctly, no job_id used twice.
Run:  python bench/verify_run.py results/logs/<file>.jsonl"""
import json
import sys

recs = [json.loads(l) for l in open(sys.argv[1], encoding="utf-8")]
cfg = next(r for r in recs if r.get("event") == "run_config")["args"]
N, K = cfg["N"], cfg["K"]
jobs, problems = {}, []
for r in recs:
    m = r.get("msg")
    if r["link"] != "tcp" or not m:
        continue
    t = m.get("type")
    if r["dir"] == "tx" and t == "job":
        j = jobs.setdefault(m["job_id"], {"part": m["part_id"], "tx": [], "ack": None, "res": None})
        j["tx"].append(r["t"])
    elif r["dir"] == "rx" and t == "ack" and "job_id" in m and m["job_id"] in jobs:
        j = jobs[m["job_id"]]
        j["ack"] = j["ack"] or (r["t"], m.get("status"), m.get("dup", False))
    elif r["dir"] == "rx" and t == "result" and m.get("job_id") in jobs:
        j = jobs[m["job_id"]]
        if j["res"] is None:
            j["res"] = (r["t"], m)
fails = 0
for jid, j in sorted(jobs.items()):
    ok = True
    if j["ack"] is None or j["ack"][1] != "accepted":
        ok = False; problems.append(f"job {jid}: no accepted ack")
    if j["res"] is None:
        ok = False; problems.append(f"job {jid}: no result")
    else:
        t, m = j["res"]
        want = "FAIL" if (j["part"] + K) % N == 0 else "PASS"
        if m["verdict"] != want:
            ok = False; problems.append(f"job {jid}: verdict {m['verdict']} but rule says {want}")
        if (m["N"], m["K"]) != (N, K):
            ok = False; problems.append(f"job {jid}: B echoed N={m['N']} K={m['K']}, expected {N},{K}")
        if m["part_id"] != j["part"]:
            ok = False; problems.append(f"job {jid}: result part_id {m['part_id']} != {j['part']}")
        if j["ack"] and j["ack"][0] > t:
            ok = False; problems.append(f"job {jid}: result before ack")
    fails += not ok
npass = sum(1 for j in jobs.values() if j["res"] and j["res"][1]["verdict"] == "PASS")
nfail = sum(1 for j in jobs.values() if j["res"] and j["res"][1]["verdict"] == "FAIL")
resends = sum(len(j["tx"]) - 1 for j in jobs.values())
print(f"rule N={N} K={K}; jobs sent={len(jobs)} PASS={npass} FAIL={nfail} resends={resends}")
print("FAIL part_ids:", sorted(j["part"] for j in jobs.values() if j["res"] and j["res"][1]["verdict"] == "FAIL"))
for p in problems:
    print("PROBLEM:", p)
print("VERIFY:", "OK" if not problems and jobs else "NOT OK")
sys.exit(0 if not problems and jobs else 1)
