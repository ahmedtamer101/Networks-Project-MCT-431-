"""Hardware check for station A over USB serial (SLIP + JSON). It plays the gateway for A only:
acks parts, never computes any verdict. Checks: heartbeat, start/ack/done, parts with unique ids,
queue_full blocking (we reject part 3 twice), duplicate command (same cmd_id sent twice),
pause/resume, and final return to Idle.
Run:  python bench/a_serial_check.py COM6 results/logs/a_serial_check.jsonl"""
import json
import sys
import time
from datetime import datetime

import serial

sys.path.insert(0, __file__.replace("\\", "/").rsplit("/bench/", 1)[0] + "/gateway")
from s7proto import SlipDecoder, slip_encode  # noqa: E402

port, out = sys.argv[1], sys.argv[2]
ser = serial.Serial()
ser.port, ser.baudrate, ser.timeout = port, 115200, 0.02
ser.dtr = False
ser.rts = False
ser.open()
dec = SlipDecoder()
logf = open(out, "w", encoding="utf-8", buffering=1)
t0 = time.perf_counter()
OFF = int(time.time()) % 1000000 * 10  # fresh command ids each run (A remembers old ones on purpose)


def log(d, **kw):
    r = {"t": round(time.perf_counter() - t0, 3), "wall": datetime.now().isoformat(timespec="milliseconds"), "dir": d, **kw}
    logf.write(json.dumps(r) + "\n")
    print(r["t"], d, kw.get("msg", kw))


def tx(m):
    log("tx", msg=m)
    ser.write(slip_encode(json.dumps(m, separators=(",", ":")).encode()))


rejects = {}   # job_id -> times we answered queue_full
seen_cmd = {}  # cmd_id -> list of replies
parts = []
state = "?"
checks = []


def poll(seconds):
    global state
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        for fr in dec.feed(ser.read(256)):
            try:
                m = json.loads(fr)
            except Exception:
                log("junk", hex=fr[:40].hex())
                continue
            log("rx", msg=m)
            t = m.get("type")
            if t == "hb":
                state = m.get("state")
            elif t == "part":
                jid = m["job_id"]
                if jid == 1001003 and rejects.get(jid, 0) < 2:  # part 3: pretend the queue is full twice
                    rejects[jid] = rejects.get(jid, 0) + 1
                    tx({"v": 1, "type": "ack", "job_id": jid, "status": "rejected", "reason": "queue_full"})
                else:
                    parts.append((jid, m["part_id"], time.perf_counter() - t0))
                    tx({"v": 1, "type": "ack", "job_id": jid, "status": "accepted"})
            elif t in ("ack", "done"):
                seen_cmd.setdefault(m.get("cmd_id"), []).append(m)


def check(name, ok):
    checks.append((name, ok))
    print(("PASS  " if ok else "FAIL  ") + name)
    log("check", name=name, ok=ok)


poll(2.5)  # let A boot and send heartbeats
check("A sends heartbeats (state Idle)", state == "Idle")
tx({"v": 1, "type": "set_cycle_ms", "cmd_id": OFF + 1, "ms": 300})
poll(0.5)
tx({"v": 1, "type": "start", "cmd_id": OFF + 2, "target": 6, "job_base": 1001000})
poll(0.3)
tx({"v": 1, "type": "start", "cmd_id": OFF + 2, "target": 6, "job_base": 1001000})  # DUPLICATE: must not restart the batch
poll(0.5)
check("start: ack accepted then done applied", [m.get("status") or m.get("result") for m in seen_cmd.get(OFF + 2, [])][:2] == ["accepted", "applied"])
check("duplicate start answered with dup:true and not run twice",
      any(m.get("dup") for m in seen_cmd.get(OFF + 2, [])) and len([p for p in parts if p[0] == 1001001]) <= 1)
poll(0.6)
tx({"v": 1, "type": "pause", "cmd_id": OFF + 3})
poll(1.3)  # state is only reported by the 1 s heartbeat
n_at_pause = len(parts)
check("pause accepted, state Paused", state == "Paused")
poll(1.5)
check("no new parts while Paused", len(parts) == n_at_pause)
tx({"v": 1, "type": "resume", "cmd_id": OFF + 4})
poll(5.0)
ids = [p[0] for p in parts]
check("all 6 parts produced with unique ids 1001001..1001006", ids == [1001000 + i for i in range(1, 7)])
check("part 3 was held and retried (queue_full x2) with the SAME job_id", rejects.get(1001003) == 2)
check("A returned to Idle after the batch", state == "Idle")
tx({"v": 1, "type": "pause", "cmd_id": OFF + 5})
poll(0.5)
check("pause while Idle rejected (bad_state)", any(m.get("reason") == "bad_state" for m in seen_cmd.get(OFF + 5, [])))
tx({"v": 1, "type": "set_cycle_ms", "cmd_id": OFF + 6, "ms": 5})
poll(0.5)
check("set_cycle_ms 5 rejected (out_of_range)", any(m.get("reason") == "out_of_range" for m in seen_cmd.get(OFF + 6, [])))
gaps = [round(parts[i + 1][2] - parts[i][2], 2) for i in range(len(parts) - 1)]
print("gaps between parts (s):", gaps)
log("summary", gaps=gaps, junk=dec.errors)
print("RESULT:", "ALL PASS" if all(ok for _, ok in checks) else "SOME FAILED")
ser.close()
