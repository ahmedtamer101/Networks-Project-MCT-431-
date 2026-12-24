"""Capture 10 (Req. III / VII): a production batch; a job request and its result with the same job_id.
The gateway server must already run. Starts a 10-part batch through the HTTP API (what the web page's Start button
does) with N=4, K=0 (every part whose (part_id + 0) mod 4 == 0 is rejected), then waits until it is complete.

  python bench/captures/cap10_production_job.py            take the capture
  python bench/captures/cap10_production_job.py annotate   add the packet comments
"""
import json, os, sys, time, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import capture_tools as ct

B = "192.168.137.132"
RAW = "20261224_production_job.raw.pcapng"
URL = "http://127.0.0.1:8080"


def http(path, body=None):
    req = urllib.request.Request(URL + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def run_batch():
    st = http("/api/status")[1]
    assert st["state"] == "Idle" and st["mode"] == "production", f"not ready: {st['state']} {st['mode']}"
    code, res = http("/api/start", {"target": 10, "cycle_ms": 300, "inspect_ms": 150, "N": 4, "K": 0})
    print("start ->", code, res)
    end = time.time() + 40
    while time.time() < end:
        time.sleep(0.5)
        st = http("/api/status")[1]
        b = st["batch"]
        if st["state"] == "Idle" and b["inspected"] >= b["target"] > 0:
            print("batch complete:", b)
            return 0
    print("batch did not complete in 40 s:", st["state"], st["batch"])
    return 1


def capture():
    rc = ct.run_capture([(ct.HOTSPOT, f"host {B}", RAW)], [sys.executable, os.path.abspath(__file__), "batch"],
                        cwd=ct.ROOT, lead=2.0, tail=2.0, max_s=90)
    print("batch exit code", rc)


def frames_msgs(raw):
    """TCP port 5000 packets with their JSON messages."""
    out = ct._tshark(raw, "tcp.port==5000 && tcp.len>0", ("frame.number", "frame.time_relative", "ip.src", "tcp.payload"))
    res = []
    for l in out.splitlines():
        a = l.split("\t")
        if len(a) < 4:
            continue
        b = bytes.fromhex(a[3].replace(":", ""))
        i = 0
        while i + 2 <= len(b):
            n = int.from_bytes(b[i:i + 2], "big")
            body = b[i + 2:i + 2 + n]
            i += 2 + n
            try:
                m = json.loads(body)
            except ValueError:
                continue
            res.append(dict(n=int(a[0]), t=float(a[1]), gw=a[2].endswith(".1"), msg=m))
    return res


def annotate():
    raw = os.path.join(ct.RAWDIR, RAW)
    out = os.path.join(ct.CAPDIR, RAW.replace(".raw", ""))
    M = frames_msgs(raw)
    jobs = [m for m in M if m["gw"] and m["msg"].get("type") == "job"]
    results = [m for m in M if not m["gw"] and m["msg"].get("type") == "result"]
    acks = [m for m in M if not m["gw"] and m["msg"].get("type") == "ack" and "job_id" in m["msg"]]
    c = []
    syn = ct.frames(raw, "tcp.flags.syn==1 && tcp.flags.ack==0 && tcp.port==5000")
    hb = next(m for m in M if not m["gw"] and m["msg"].get("type") == "hb")
    c.append((hb["n"], "B's heartbeat (every 1 s): the gateway uses it to detect a dead link or stale data (Req. IX)"))
    sr = next(m for m in M if m["gw"] and m["msg"].get("type") == "set_rule")
    sra = next(m for m in M if not m["gw"] and m["msg"].get("type") == "ack" and m["msg"].get("cmd_id") == sr["msg"]["cmd_id"])
    srd = next(m for m in M if not m["gw"] and m["msg"].get("type") == "done" and m["msg"].get("cmd_id") == sr["msg"]["cmd_id"])
    c += [(sr["n"], f"Req. III: the rule is sent to B AT RUN TIME as a command: set_rule cmd_id {sr['msg']['cmd_id']}, N={sr['msg']['N']}, K={sr['msg']['K']} (not hard-coded in B)"),
          (sra["n"], f"B's ACK of cmd_id {sr['msg']['cmd_id']}: acceptance (B validated N and K)"),
          (srd["n"], f"B's DONE for cmd_id {sr['msg']['cmd_id']}: completion, result 'applied' (the rule is live)")]
    fails = [i for i, j in enumerate(jobs) if next(m for m in results if m["msg"]["job_id"] == j["msg"]["job_id"])["msg"]["verdict"] == "FAIL"]
    for k in sorted({0, fails[0], len(jobs) - 1}):
        j = jobs[k]; jid = j["msg"]["job_id"]; pid = j["msg"].get("part_id")
        ak = next(m for m in acks if m["msg"]["job_id"] == jid and m["n"] > j["n"])
        rs = next(m for m in results if m["msg"]["job_id"] == jid and m["n"] > j["n"])
        v = rs["msg"].get("verdict")
        c += [(j["n"], f"JOB REQUEST job_id {jid} for part_id {pid}, gateway -> B (Req. VII: unique id)"),
              (ak["n"], f"B's ACK of job_id {jid}: acceptance (B parsed and agreed to inspect). Not the result yet"),
              (rs["n"], f"RESULT for the SAME job_id {jid}, part_id {pid}: {v} (rule (part_id + K) mod N == 0 with N={rs['msg'].get('N')}, K={rs['msg'].get('K')}), computed on B. This is the completion, {rs['t']-j['t']:.3f} s after the request (includes the 150 ms inspection time)")]
    ct.annotate(raw, out, c, "S7 capture 10 production_job; batch of 10 parts, N=4 K=0; firmware station_b 75c16fa")
    print("annotated frames", sorted(x[0] for x in c), "same packets as raw:", ct.check_same_packets(raw, out))
    for j in jobs:
        jid = j["msg"]["job_id"]
        rs = next((m for m in results if m["msg"]["job_id"] == jid and m["n"] > j["n"]), None)
        print("  job", jid, "part", j["msg"].get("part_id"), "->", rs["msg"].get("verdict") if rs else None,
              "N,K", j["msg"].get("N", j["msg"].get("n")), j["msg"].get("K", j["msg"].get("k")))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "batch":
        sys.exit(run_batch())
    elif len(sys.argv) > 1 and sys.argv[1] == "annotate":
        annotate()
    else:
        capture()
