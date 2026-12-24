"""Safe idle tests on the real boards. Phase: A (tests 2-4, network drop, pause/resume),
B (test 5 + long pause, B built with 30 s inactivity), F (one final batch).
Starts/stops the gateway server itself and records B's USB serial text. Prints no secrets.

  python bench/safe_idle_tests.py A|2|B|F      (B flashed with encryption; serial monitor closed)
Phase A switches the Windows hotspot off and on again (bench/hotspot.ps1)."""
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime

import serial

SP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SP).replace("\\", "/")
sys.path.insert(0, ROOT + "/gateway")
from s7gw import prodcrypt, secrets_file  # noqa: E402
from s7proto import LenFrameDecoder, lenframe_encode  # noqa: E402

PHASE = sys.argv[1]
STAMP = datetime.now().strftime("%Y%m%d_%H%M%S") + "_safeidle_" + PHASE
LOGS = ROOT + "/results/logs"
checks = []
lines = []          # (host time, text) from B's USB port
stop_serial = False


def say(t):
    print(t, flush=True)
    with open(f"{LOGS}/{STAMP}_tests.txt", "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%H:%M:%S} {t}\n")


def check(name, ok, detail=""):
    checks.append(bool(ok))
    say(f"[{'PASS' if ok else 'FAIL'}] {name}  {detail}")


def serial_reader():
    s = serial.Serial()
    s.port, s.baudrate, s.timeout = "COM5", 115200, 0.2
    s.dtr = False
    s.rts = False
    s.open()
    buf = b""
    with open(f"{LOGS}/{STAMP}_b_serial.txt", "wb") as f:
        while not stop_serial:
            d = s.read(4096)
            f.write(d)
            f.flush()
            buf += d
            *full, buf = buf.split(b"\n")
            lines.extend((time.time(), x.decode("utf-8", "replace").strip()) for x in full)
    s.close()


def mark():
    return len(lines)


def find(pattern, since=0):
    return [(t, x) for t, x in lines[since:] if re.search(pattern, x)]


def wait_line(pattern, since, timeout):
    end = time.time() + timeout
    while time.time() < end:
        hit = find(pattern, since)
        if hit:
            return hit[0]
        time.sleep(0.1)
    return None


def b_ms(line):
    m = re.match(r"\[(\d+)\]", line)
    return int(m.group(1)) if m else None


def http(path, body=None):
    req = urllib.request.Request("http://localhost:8080" + path,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"} if body is not None else {})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def status():
    try:
        return http("/api/status")[1]
    except OSError:
        return None


def wait_status(cond, timeout):
    end = time.time() + timeout
    while time.time() < end:
        st = status()
        if st and cond(st):
            return st
        time.sleep(0.25)
    return status()


def healthy(st):
    return st and st["a"]["conn"] and st["b"]["conn"]


class Server:
    n = 0

    def start(self):
        Server.n += 1
        self.out = open(f"{LOGS}/{STAMP}_server{Server.n}_console.txt", "w", encoding="utf-8")
        before = set(os.listdir(LOGS))
        self.p = subprocess.Popen([sys.executable, "-u", "-m", "s7gw.server", "--serial", "COM6", "--b-host",
                                   "station-b.local", "--encrypt-b"], cwd=ROOT + "/gateway",
                                  stdout=self.out, stderr=subprocess.STDOUT)
        st = wait_status(healthy, 40)
        new = sorted(f for f in set(os.listdir(LOGS)) - before if f.endswith("_gateway.jsonl") and "safeidle" not in f)
        self.log = LOGS + "/" + new[0] if new else None
        return bool(healthy(st))

    def records(self):
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.endswith("}\n")]

    def kill(self):
        self.p.kill()
        self.p.wait()
        self.out.close()


def start_batch(target=20, inspect_ms=300):
    return http("/api/start", {"target": target, "cycle_ms": 500, "inspect_ms": inspect_ms, "N": 7, "K": 3})


def batch_ok(name, since):
    st = wait_status(lambda s: s["state"] == "Idle" and s["batch"]["inspected"] == 20, 40)
    b = st["batch"]
    check(name, st["state"] == "Idle" and b["inspected"] == 20 and b["accepted"] == 17 and b["rejected"] == 3,
          f"state {st['state']}, inspected {b['inspected']}, PASS {b['accepted']}, FAIL {b['rejected']}, "
          f"B VERDICT lines {len(find(' VERDICT ', since))}")


def hotspot(mode):
    script = open(SP + "/hotspot.ps1", encoding="utf-8").read()
    r = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=40,
                       env={**os.environ, "HOTSPOT": mode})
    out = " ".join(r.stdout.split())
    say(f"   hotspot {mode}: {out} {r.stderr.strip()[:150]}")
    return out


def old_id_probe(job_id, part_id, cmd_id):
    """A 'restarted gateway' that repeats an old job id and an old set_rule id, with the real key."""
    key = prodcrypt.load_key(secrets_file.load())
    s = socket.create_connection(("station-b.local", 5000), timeout=8)
    s.settimeout(3)
    dec, sess, got = LenFrameDecoder(max_len=512), prodcrypt.Session(key), []
    s.sendall(lenframe_encode(sess.hello()))
    pending = []
    while not sess.ready:
        pending += list(dec.feed(s.recv(1024)))
        if pending:
            sess.take_hello(pending.pop(0))

    def ask(msg, want_key, want_id):
        s.sendall(lenframe_encode(sess.seal(json.dumps(msg, separators=(",", ":")).encode())))
        end = time.time() + 4
        while time.time() < end:
            while pending:
                m = json.loads(sess.open(pending.pop(0)))
                if m.get("type") == "ack" and m.get(want_key) == want_id:
                    return m
            pending.extend(dec.feed(s.recv(1024)))
        return {}

    a = ask({"v": 1, "type": "job", "job_id": job_id, "part_id": part_id}, "job_id", job_id)
    c = ask({"v": 1, "type": "set_rule", "cmd_id": cmd_id, "N": 7, "K": 3}, "cmd_id", cmd_id)
    s.close()
    return a, c


def phase_a():
    srv = Server()
    check("server up, A and B healthy (safe idle firmware)", srv.start())
    check("   B says safe idle is enabled or is in safe idle after boot",
          any(r.get("msg", {}).get("state") == "SafeIdle" for r in srv.records() if r.get("dir") == "rx"),
          "heartbeat state SafeIdle before the first set_rule (boot with no gateway)")

    # ---- test 2: gateway stops during a long inspection ----
    m = mark()
    code, res = start_batch(target=6, inspect_ms=5000)
    check("2. long-inspection batch started", code == 200, res.get("status"))
    hit = wait_line(r'RX .*"type":"job"', m, 10)
    job = re.search(r'"job_id":(\d+),"part_id":(\d+)', hit[1]) if hit else None
    rule = find(r'RX .*"type":"set_rule"', m)
    cmd_id = int(re.search(r'"cmd_id":(\d+)', rule[0][1]).group(1)) if rule else None
    time.sleep(1.5)
    srv.kill()
    say("   gateway server killed during the inspection")
    enter = wait_line(r"SAFEIDLE enter \(link_lost\)", m, 12)
    gone = find(r"Gateway disconnected", m)
    time.sleep(6)
    stopped = find(r"SAFEIDLE job=\d+ part=\d+ stopped before its verdict", m)
    delta = (b_ms(enter[1]) - b_ms(gone[0][1])) / 1000 if enter and gone else None
    check("2. B entered safe idle (link_lost)", enter and delta is not None and 2.5 <= delta <= 4.0,
          f"{delta} s after B saw the gateway disconnect (B's clock)")
    check("2. job stopped before its verdict", job and stopped and f"job={job.group(1)} " in stopped[0][1],
          stopped[0][1] if stopped else "no line")
    check("2. no VERDICT for it", job and not find(rf" VERDICT job={job.group(1)} ", m))

    # ---- test 3: old ids again ----
    a, c = old_id_probe(int(job.group(1)), int(job.group(2)), cmd_id)
    check("3. old job id refused", a.get("status") == "rejected" and a.get("reason") == "aborted",
          f"{a.get('status')} {a.get('reason')} dup={a.get('dup')}")
    check("3. old set_rule does not re-arm B", c.get("status") == "rejected" and c.get("reason") == "safe_idle",
          f"{c.get('status')} {c.get('reason')}")
    check("3. still no VERDICT for that job", not find(rf" VERDICT job={job.group(1)} ", m))

    # ---- test 4: restart, new batch ----
    check("4. restarted server, A and B healthy", srv.start())
    m = mark()
    code, res = start_batch()
    check("4. new batch accepted", code == 200, f"{res.get('status')} {res.get('reason') or ''}")
    check("4. B left safe idle", wait_line(r"SAFEIDLE leave", m, 5))
    batch_ok("4. batch completes N=7 K=3", m)

    # ---- network drop: hotspot off and on during a batch ----
    m = mark()
    code, res = start_batch()
    check("N. batch started", code == 200)
    time.sleep(4)
    t_off = time.time()
    try:
        check("N. hotspot switched off", "state: Off" in hotspot("off"))
        st = wait_status(lambda s: s["state"] == "Fault", 10)
        check("N. gateway went to Fault", st["state"] == "Fault", st.get("fault"))
        enter = wait_line(r"SAFEIDLE enter \(link_lost\)", m, 10)
        check("N. B entered safe idle", enter, enter[1] if enter else "no line")
        time.sleep(2)
    finally:
        if "state: On" not in hotspot("on"):
            time.sleep(3)
            hotspot("on")
    t_on = time.time()
    st = wait_status(healthy, 60)
    check("N. B back after the hotspot returned", healthy(st), f"{time.time() - t_on:.1f} s after the hotspot-on command returned")
    n_before = st["batch"]["inspected"]
    code, res = http("/api/stop", {})
    check("N. operator stop: Fault -> Idle", code == 200 and res.get("state") == "Idle", f"{res.get('status')} {res.get('state')}")
    say(f"   parts counted in the faulted batch: {n_before} of 20 (unfinished ones are not counted)")
    m = mark()
    wait_status(healthy, 20)
    code, res = start_batch()
    check("N. next batch accepted", code == 200, f"{res.get('status')} {res.get('reason') or ''}")
    check("N. B left safe idle", wait_line(r"SAFEIDLE leave", m, 5))
    batch_ok("N. recovery batch N=7 K=3", m)

    # ---- short pause / resume ----
    m = mark()
    code, res = start_batch()
    check("P. batch started", code == 200)
    time.sleep(3)
    code, res = http("/api/pause", {})
    check("P. pause", code == 200 and res.get("state") == "Paused", res.get("state"))
    time.sleep(8)
    code, res = http("/api/resume", {})
    check("P. resume", code == 200 and res.get("state") == "Running", res.get("state"))
    batch_ok("P. batch continues and completes", m)
    check("P. no safe idle during an 8 s pause", not find(r"SAFEIDLE enter", m))
    srv.kill()


def phase_2():
    srv = Server()
    check("server up", srv.start())
    m = mark()
    code, res = start_batch(target=6, inspect_ms=5000)
    check("2. long-inspection batch started", code == 200, res.get("status"))
    hit = wait_line(r'RX .*"type":"job"', m, 10)
    job = re.search(r'"job_id":(\d+)', hit[1]) if hit else None
    time.sleep(1.5)
    t_kill = time.time()
    srv.kill()
    enter = wait_line(r"SAFEIDLE enter \(link_lost\)", m, 12)
    delta = round(enter[0] - t_kill, 2) if enter else None
    check("2. safe idle (link_lost) about 3 s after the gateway stopped", delta is not None and 2.5 <= delta <= 4.0,
          f"{delta} s from killing the server to B's log line (PC clock)")
    time.sleep(6)
    stopped = find(r"SAFEIDLE job=\d+ part=\d+ stopped before its verdict", m)
    check("2. job stopped before its verdict", job and stopped and f"job={job.group(1)} " in stopped[0][1],
          stopped[0][1] if stopped else "no line")
    check("2. no VERDICT for it", job and not find(rf" VERDICT job={job.group(1)} ", m))


def phase_b():
    srv = Server()
    check("server up (B built with 30 s inactivity)", srv.start())
    m = mark()
    code, res = start_batch()
    check("5. a batch first, so the timer starts from real work", code == 200)
    batch_ok("5. batch N=7 K=3", m)
    m = mark()
    say("   gateway idle now ...")
    enter = wait_line(r"SAFEIDLE enter \(inactive\)", m, 40)
    last_job = find(r'RX .*"type":"job"', 0)
    delta = (b_ms(enter[1]) - b_ms(last_job[-1][1])) / 1000 if enter and last_job else None
    check("5. B entered safe idle (inactive)", delta is not None and 29 <= delta <= 32, f"{delta} s after the last job (B's clock)")
    time.sleep(2.5)
    hb = [r["msg"] for r in srv.records() if r.get("dir") == "rx" and r.get("msg", {}).get("type") == "hb"
          and r["msg"].get("dev") == "station_b"][-1]
    check("5. heartbeat says SafeIdle / inactive", hb.get("state") == "SafeIdle" and hb.get("safe_idle") == "inactive",
          f"state={hb.get('state')} safe_idle={hb.get('safe_idle')} rule_set={hb.get('rule_set')}")

    # ---- long pause, as described in the doc ----
    m = mark()
    code, res = start_batch()
    check("L. new batch re-arms B", code == 200 and wait_line(r"SAFEIDLE leave", m, 5))
    time.sleep(3)
    code, res = http("/api/pause", {})
    check("L. pause", res.get("state") == "Paused", res.get("state"))
    time.sleep(35)
    code, res = http("/api/resume", {})
    say(f"   resume after 35 s: {res.get('status')} {res.get('state')}")
    st = wait_status(lambda s: s["state"] == "Fault", 10)
    check("L. B refuses the next job, gateway goes to Fault", st["state"] == "Fault" and "safe_idle" in (st.get("fault") or ""),
          st.get("fault"))
    code, res = http("/api/stop", {})
    check("L. operator stop: Fault -> Idle", res.get("state") == "Idle", res.get("state"))
    m = mark()
    wait_status(healthy, 20)
    code, res = start_batch()
    check("L. next batch accepted", code == 200, f"{res.get('status')} {res.get('reason') or ''}")
    batch_ok("L. recovery batch N=7 K=3", m)
    srv.kill()


def phase_f():
    srv = Server()
    check("server up (default times)", srv.start())
    m = mark()
    code, res = start_batch()
    check("F. batch accepted", code == 200)
    batch_ok("F. dashboard batch N=7 K=3", m)
    hb = [r["msg"] for r in srv.records() if r.get("dir") == "rx" and r.get("msg", {}).get("dev") == "station_b"
          and r["msg"].get("type") == "hb"]
    say(f"   B firmware in heartbeat: {hb[-1].get('fw')}")
    say(f"   B boot/safe idle lines: {[x for _, x in find('SAFEIDLE enabled')]}")
    srv.kill()


say(f"phase {PHASE}")
th = threading.Thread(target=serial_reader, daemon=True)
th.start()
time.sleep(0.5)
broker = subprocess.Popen(["C:/Program Files/mosquitto/mosquitto.exe", "-c", "mosquitto/mosquitto.conf"], cwd=ROOT,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
servers = []
_orig_start = Server.start


def _tracked(self):
    servers.append(self)
    return _orig_start(self)


Server.start = _tracked
try:
    {"2": phase_2, "A": phase_a, "B": phase_b, "F": phase_f}[PHASE]()
except Exception as e:
    check(f"script error: {type(e).__name__}: {e}", False)
finally:
    for s in servers:
        if s.p.poll() is None:
            s.kill()
    broker.kill()
    stop_serial = True
    th.join(2)
say(f"{sum(checks)}/{len(checks)} checks passed")
sys.exit(0 if checks and all(checks) else 1)
