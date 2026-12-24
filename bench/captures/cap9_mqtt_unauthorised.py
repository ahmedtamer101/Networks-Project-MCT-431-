"""Capture 9 (Req. X): an operator command with a WRONG token and a malformed command are rejected and logged; and
a user without the right to publish on s7/op/cmd is refused by the broker (ACL).
Only throwaway users (captop, captest) and a fake token are used, so no real password or token is captured.
The gateway server must already run (started before the capture, so its own login is not in the file).

  python bench/captures/cap9_mqtt_unauthorised.py            (take the capture; needs env CAPOP_PW_FILE, CAPTEST_PW_FILE)
  python bench/captures/cap9_mqtt_unauthorised.py annotate
"""
import json, os, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import capture_tools as ct

RAW = "20261224_mqtt_unauthorised.raw.pcapng"
FAKE_TOKEN = "this-is-a-fake-token"
CMD_ID_BASE = 4_000_000_000     # far from the ids real clients use


def client():
    import paho.mqtt.client as mqtt
    cop = open(os.environ["CAPOP_PW_FILE"]).read().strip()
    cte = open(os.environ["CAPTEST_PW_FILE"]).read().strip()
    acks, ev = [], threading.Event()

    def on_msg(c, u, m):
        if m.topic == "s7/op/ack":
            acks.append(json.loads(m.payload)); ev.set()

    def mk(user, pw, cid):
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cid, protocol=mqtt.MQTTv5)
        c.username_pw_set(user, pw)
        c.on_message = on_msg
        c.connect("127.0.0.1", 1883)
        c.loop_start()
        return c

    op = mk("captop", cop, "s7-cap9-operator")
    op.subscribe("s7/op/ack", 1)
    time.sleep(0.5)
    # 1. valid format, WRONG token
    cmd = {"v": 1, "cmd_id": CMD_ID_BASE + 1, "token": FAKE_TOKEN, "action": "start",
           "target": 5, "cycle_ms": 500, "inspect_ms": 200, "N": 3, "K": 0}
    ev.clear(); op.publish("s7/op/cmd", json.dumps(cmd), qos=1); ev.wait(3)
    print("wrong token ->", acks[-1] if acks else "NO ACK")
    time.sleep(0.5)
    # 2. malformed (not JSON)
    n = len(acks)
    ev.clear(); op.publish("s7/op/cmd", "this is not json {", qos=1); ev.wait(3)
    print("malformed   ->", acks[-1] if len(acks) > n else "NO ACK")
    time.sleep(0.5)
    # 3. a user that may NOT publish on s7/op/cmd (broker ACL)
    te = mk("captest", cte, "s7-cap9-captest")
    time.sleep(0.5)
    info = te.publish("s7/op/cmd", json.dumps({"v": 1, "cmd_id": CMD_ID_BASE + 3, "token": FAKE_TOKEN,
                                               "action": "stop"}), qos=1)
    time.sleep(1.0)
    print("captest publish on s7/op/cmd: broker answered (see PUBACK reason code in the capture)")
    te.loop_stop(); op.loop_stop()


def capture():
    env = {"CAPOP_PW_FILE": os.environ["CAPOP_PW_FILE"], "CAPTEST_PW_FILE": os.environ["CAPTEST_PW_FILE"]}
    rc = ct.run_capture([(ct.LOOPBACK, "tcp port 1883", RAW)], [sys.executable, os.path.abspath(__file__), "client"],
                        cwd=ct.ROOT, env=env, lead=2.0, tail=1.5, max_s=60)
    print("client exit code", rc)


def annotate():
    raw = os.path.join(ct.RAWDIR, RAW)
    out = os.path.join(ct.CAPDIR, RAW.replace(".raw", ""))
    rows = []
    for l in ct._tshark(raw, "mqtt", ("frame.number", "frame.time_relative", "tcp.srcport", "tcp.dstport",
                                      "mqtt.msgtype", "mqtt.topic", "mqtt.username", "mqtt.msg")).splitlines():
        a = l.split("\t") + [""] * 8
        txt = ""
        if a[7]:
            try:
                txt = bytes.fromhex(a[7].replace(":", "")).decode("utf-8", "replace")
            except ValueError:
                pass
        rows.append(dict(n=int(a[0]), t=float(a[1]), sp=a[2], dp=a[3], type=a[4], topic=a[5], user=a[6], txt=txt))
    cmds = [r for r in rows if r["type"] == "3" and r["topic"] == "s7/op/cmd"]
    acks = [r for r in rows if r["type"] == "3" and r["topic"] == "s7/op/ack"]
    conn = [r for r in rows if r["type"] == "1"]
    c = []
    c.append((conn[0]["n"], "CONNECT as the test operator 'captop' (throwaway user; MQTT sends the password in clear text, real passwords are never captured)"))
    c.append((next(r for r in rows if r["type"] == "8")["n"], "captop subscribes to the ack topic s7/op/ack"))
    wrong = next(r for r in cmds if "fake-token" in r["txt"] and r["sp"] != "1883" and '"start"' in r["txt"])
    c.append((wrong["n"], "Req. X: command 'start' with a WRONG token (fake) published on s7/op/cmd by captop"))
    fwd = next(r for r in cmds if r["n"] > wrong["n"] and r["sp"] == "1883" and '"start"' in r["txt"])
    c.append((fwd["n"], "the broker forwards it to the gateway (the gateway is the only one that checks the token)"))
    ack1 = next(r for r in acks if r["n"] > fwd["n"] and r["sp"] != "1883")
    c.append((ack1["n"], "gateway REJECTS it: status rejected, reason unauthorized, state still Idle (nothing was started). Logged by the gateway, see results/logs/*_operator_cmds.jsonl"))
    mal = next(r for r in cmds if r["txt"].startswith("this is not json") and r["sp"] != "1883")
    c.append((mal["n"], "malformed command: the body is not JSON"))
    ack2 = next(r for r in acks if r["n"] > mal["n"] and r["sp"] != "1883")
    c.append((ack2["n"], "gateway REJECTS it: reason bad_json (checked before anything else). Logged."))
    c.append((conn[1]["n"], "CONNECT as 'captest', a user that has NO right to publish on s7/op/cmd (broker ACL)"))
    deny = next(r for r in cmds if r["n"] > conn[1]["n"] and r["sp"] != "1883")
    c.append((deny["n"], "captest publishes on s7/op/cmd (QoS 1): refused at the broker layer"))
    puback = next(r for r in rows if r["type"] == "4" and r["n"] > deny["n"] and r["sp"] == "1883")
    c.append((puback["n"], "broker's PUBACK with Reason Code 'Not authorized (135)': the broker dropped the publish, it never reached the gateway (no forward, no ack follows)"))
    ct.annotate(raw, out, c, "S7 capture 9 mqtt_unauthorised (Req. X); only throwaway users captop/captest and a fake token")
    print("annotated frames", [x[0] for x in c], "same packets as raw:", ct.check_same_packets(raw, out))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "client":
        client()
    elif len(sys.argv) > 1 and sys.argv[1] == "annotate":
        annotate()
    else:
        capture()
