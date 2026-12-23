"""MQTT operator interface test (Req. X): good commands work, bad ones are rejected AND logged.

  python bench/mqtt_operator_test.py                 (gateway server + Mosquitto must be running)
  python bench/mqtt_operator_test.py --port 1884     (if the broker uses another port)

Layer 1 = broker (login, ACL). Layer 2 = gateway (token, format, ranges, state, duplicate id).
Passwords and the token come from gateway/secrets.json and are never printed or saved.
Writes results/logs/<time>_mqtt_operator_test.json (what each step expected and saw) and a copy of
the new lines of mosquitto/mosquitto.log. The gateway's own log of rejects is
results/logs/<time>_operator_cmds.jsonl (written by the server)."""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime

import paho.mqtt.client as mqtt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "gateway"))
from s7gw import secrets_file  # noqa: E402

T_CMD, T_ACK, T_STATUS = "s7/op/cmd", "s7/op/ack", "s7/gw/status"
NOT_AUTHORIZED = 135  # MQTT v5 reason code 0x87


class Client:
    def __init__(self, host, port, user, pw, proto=mqtt.MQTTv5, cid="s7-test"):
        self.cond = threading.Condition()
        self.acks, self.status, self.connect_rc, self.puback = [], None, None, {}
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cid, protocol=proto)
        if user is not None:
            c.username_pw_set(user, pw)
        c.on_connect, c.on_message, c.on_publish = self._on_connect, self._on_message, self._on_publish
        self.c, self.host, self.port = c, host, port

    def _on_connect(self, c, u, flags, rc, props=None):
        with self.cond:
            self.connect_rc = rc
            self.cond.notify_all()

    def _on_message(self, c, u, m):
        with self.cond:
            if m.topic == T_ACK:
                self.acks.append(json.loads(m.payload))
            elif m.topic == T_STATUS:
                self.status = json.loads(m.payload)
            self.cond.notify_all()

    def _on_publish(self, c, u, mid, rc, props=None):
        with self.cond:
            self.puback[mid] = rc
            self.cond.notify_all()

    def connect(self, timeout=4.0):
        self.c.connect_async(self.host, self.port)
        self.c.loop_start()
        end = time.time() + timeout
        with self.cond:
            while self.connect_rc is None and time.time() < end:
                self.cond.wait(0.2)
        return self.connect_rc

    def close(self):
        self.c.disconnect()
        self.c.loop_stop()

    def publish(self, topic, payload):
        info = self.c.publish(topic, payload, qos=1)
        end = time.time() + 3
        with self.cond:
            while info.mid not in self.puback and time.time() < end:
                self.cond.wait(0.2)
        return self.puback.get(info.mid)

    def wait_ack(self, cmd_id, timeout=4.0):
        end = time.time() + timeout
        with self.cond:
            while time.time() < end:
                for a in self.acks:
                    if a.get("cmd_id") == cmd_id:
                        self.acks.remove(a)
                        return a
                self.cond.wait(0.2)
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--secrets", default=None)
    a = ap.parse_args()
    sec = secrets_file.load(a.secrets)
    if sec is None:
        print("no gateway/secrets.json: run python mosquitto/make_users.py first")
        return 2
    host = a.host or sec["mqtt"].get("host", "127.0.0.1")
    port = a.port or sec["mqtt"]["port"]
    users, token = sec["mqtt"]["users"], sec["token"]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    logdir = os.path.join(ROOT, "results", "logs")
    os.makedirs(logdir, exist_ok=True)
    mlog = os.path.join(ROOT, "mosquitto", "mosquitto.log")
    mlog_start = os.path.getsize(mlog) if os.path.exists(mlog) else None
    base = int(time.time()) % 1_000_000_000
    rows = []

    def check(name, expected, observed, ok):
        rows.append({"step": name, "expected": expected, "observed": observed, "pass": bool(ok)})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: expected {expected}; saw {observed}")

    # ---------- layer 1: the broker ----------
    rc = Client(host, port, "operator", "definitely-wrong-password", mqtt.MQTTv311, "s7-t-badpw")
    r = rc.connect()
    rc.close()
    check("L1 wrong password", "login refused", f"{r}", r is not None and r.is_failure)

    rc = Client(host, port, None, None, mqtt.MQTTv311, "s7-t-anon")
    r = rc.connect()
    rc.close()
    check("L1 no login (anonymous)", "login refused", f"{r}", r is not None and r.is_failure)

    op = Client(host, port, "operator", users["operator"], cid="s7-t-operator")
    r = op.connect()
    check("L1 operator login", "login accepted", f"{r}", r is not None and not r.is_failure)
    if r is None or r.is_failure:
        print("cannot continue without the operator login (is the broker running with our config?)")
        return 1
    op.c.subscribe([(T_ACK, 1), (T_STATUS, 1)])
    time.sleep(0.8)

    viewer = Client(host, port, "viewer", users["viewer"], cid="s7-t-viewer")
    r = viewer.connect()
    check("L1 viewer login", "login accepted", f"{r}", r is not None and not r.is_failure)
    cmd_v = base + 900
    pa = viewer.publish(T_CMD, json.dumps({"v": 1, "cmd_id": cmd_v, "token": token, "action": "set_mode", "mode": "production"}))
    ack = op.wait_ack(cmd_v, timeout=2.0)
    check("L1 viewer may not publish a command (ACL)", "broker refuses (reason 135) and no ack comes",
          f"publish reason={pa}, ack={'none' if ack is None else 'GOT ONE'}",
          pa is not None and getattr(pa, "value", pa) == NOT_AUTHORIZED and ack is None)
    viewer.close()

    pa = op.publish("s7/b/job", json.dumps({"v": 1, "type": "job", "job_id": 1, "part_id": 1}))
    check("L1 operator may not publish to s7/b/job (ACL)", "broker refuses (reason 135)", f"publish reason={pa}",
          pa is not None and getattr(pa, "value", pa) == NOT_AUTHORIZED)

    # ---------- layer 2: the gateway ----------
    def good(cmd_id, action, **f):
        return {"v": 1, "cmd_id": cmd_id, "token": token, "action": action, **f}

    def send(name, payload, cmd_id, want_status, want_reason=None, want_dup=False):
        raw = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
        op.publish(T_CMD, raw)
        ack = op.wait_ack(cmd_id)
        if ack is None:
            return check(name, f"{want_status} {want_reason or ''}", "no ack (timeout)", False)
        ok = (ack.get("status") == want_status and ack.get("reason") == want_reason
              and bool(ack.get("dup")) == want_dup)
        check(name, f"{want_status} {want_reason or ''}{' dup' if want_dup else ''}".strip(),
              f"{ack.get('status')} {ack.get('reason') or ''}{' dup' if ack.get('dup') else ''}".strip(), ok)

    i = base
    send("L2 wrong token", {**good(i + 1, "start", target=5, cycle_ms=100, inspect_ms=50, N=7, K=3), "token": "wrong"},
         i + 1, "rejected", "unauthorized")
    m = good(i + 2, "start", target=5, cycle_ms=100, inspect_ms=50, N=7, K=3)
    del m["token"]
    send("L2 no token", m, i + 2, "rejected", "unauthorized")
    send("L2 not JSON", "this is not json {", None, "rejected", "bad_json")
    send("L2 N out of range", good(i + 3, "start", target=5, cycle_ms=100, inspect_ms=50, N=0, K=3),
         i + 3, "rejected", "out_of_range")
    send("L2 K wrong type", good(i + 4, "start", target=5, cycle_ms=100, inspect_ms=50, N=7, K="three"),
         i + 4, "rejected", "bad_field")
    send("L2 field missing", {k: v for k, v in good(i + 5, "start", target=5, cycle_ms=100, inspect_ms=50, N=7).items()},
         i + 5, "rejected", "bad_field")
    send("L2 unknown action", good(i + 6, "self_destruct"), i + 6, "rejected", "bad_type")
    send("L2 pause while Idle", good(i + 7, "pause"), i + 7, "rejected", "bad_state")
    send("L2 set_mode production", good(i + 8, "set_mode", mode="production"), i + 8, "accepted")
    send("L2 same cmd_id again", good(i + 8, "set_mode", mode="production"), i + 8, "accepted", want_dup=True)
    send("L2 set_mode benchmark (placeholder)", good(i + 9, "set_mode", mode="benchmark"), i + 9, "accepted")
    send("L2 start in benchmark mode", good(i + 10, "start", target=5, cycle_ms=100, inspect_ms=50, N=7, K=3),
         i + 10, "rejected", "bad_state")
    send("L2 set_mode back to production", good(i + 11, "set_mode", mode="production"), i + 11, "accepted")
    with op.cond:
        st = op.status
    check("status is published and retained", "a status with a state", f"{(st or {}).get('state')}",
          st is not None and "state" in st)
    op.close()

    n_pass = sum(r["pass"] for r in rows)
    out = os.path.join(logdir, f"{stamp}_mqtt_operator_test.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"date": datetime.now().isoformat(timespec="seconds"), "broker": f"{host}:{port}",
                   "note": "passwords and token not recorded", "passed": n_pass, "total": len(rows), "steps": rows}, f, indent=1)
    print(f"\n{n_pass}/{len(rows)} checks passed. Saved {os.path.relpath(out, ROOT)}")
    if mlog_start is not None and os.path.exists(mlog):
        time.sleep(0.5)
        # Mosquitto on Windows leaves its log with a permission list nobody can read; reset it (our own file).
        subprocess.run(["icacls", mlog, "/reset"], capture_output=True)
        with open(mlog, "rb") as f:
            f.seek(mlog_start)
            chunk = f.read().decode("utf-8", "replace")
        mout = os.path.join(logdir, f"{stamp}_mosquitto_excerpt.log")
        with open(mout, "w", encoding="utf-8") as f:
            f.write(chunk)
        print(f"Saved broker log lines from this test: {os.path.relpath(mout, ROOT)}")
    return 0 if n_pass == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
