"""Capture 5: MQTT QoS 1 on loopback (gateway <-> broker) and on the hotspot (broker <-> B), at the same time."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import capture_tools as ct

def capture():
    B = "192.168.137.132"
    env = {"S7_MQTT_USER": "captest", "S7_MQTT_PASS": open(os.environ["CAPTEST_PW_FILE"]).read().strip()}
    rc = ct.run_capture(
        [(ct.LOOPBACK, "tcp port 1883", "20261224_mqtt_qos1_loopback.raw.pcapng"),
         (ct.HOTSPOT, f"host {B} and tcp port 1883", "20261224_mqtt_qos1_hotspot.raw.pcapng")],
        [sys.executable, "-m", "s7gw.bench", "--campaign", "cap_mqtt_q1", "--protocols", "mqtt_qos1",
         "--sizes", "64", "--rates", "10", "--reps", "1", "--count", "20"],
        cwd=os.path.join(ct.ROOT, "gateway"), env=env)
    print("bench exit code", rc)



def annotate():
    """packet comments (editcap -a); the packets themselves are not changed."""
    def fld(path, flt, fields):
        out = ct._tshark(path, flt, fields)
        return [l.split("\t") for l in out.splitlines()]
    for side in ("loopback", "hotspot"):
        raw = os.path.join(ct.RAWDIR, f"20261224_mqtt_qos1_{side}.raw.pcapng")
        out = os.path.join(ct.CAPDIR, f"20261224_mqtt_qos1_{side}.pcapng")
        rows = fld(raw, "mqtt.msgtype==3 || mqtt.msgtype==4 || mqtt.msgtype==1 || mqtt.msgtype==8",
                   ("frame.number", "ip.src", "mqtt.msgtype", "mqtt.topic", "mqtt.msgid", "frame.time_relative"))
        c = []
        req = next(r for r in rows if r[2] == "3" and r[3].endswith("req/q1"))
        mid = req[4]
        # PUBACK for that request = first type 4 with the same msgid after it, from the other side
        puback_req = next(r for r in rows if r[2] == "4" and r[4] == mid and int(r[0]) > int(req[0]))
        ans = next(r for r in rows if r[2] == "3" and r[3].endswith("resp/q1") and int(r[0]) > int(req[0]))
        puback_ans = next(r for r in rows if r[2] == "4" and r[4] == ans[4] and int(r[0]) > int(ans[0]))
        if side == "loopback":
            conn = next(r for r in rows if r[2] == "1")
            sub = next(r for r in rows if r[2] == "8")
            c += [(int(conn[0]), "CONNECT as the test user captest (MQTT sends the password in clear text; real passwords are never captured)"),
                  (int(sub[0]), "gateway subscribes to the answer topic s7/bench/b/resp/q1 at QoS 1")]
            c += [(int(req[0]), "request PUBLISH, QoS 1, topic s7/bench/b/req/q1, ATR (test_id, seq 0, payload_len, payload, CRC) in the payload"),
                  (int(puback_req[0]), "PUBACK from the broker = the broker accepted the publish = DELIVERY to the broker only, NOT completion"),
                  (int(ans[0]), f"B's application answered (via the broker) = COMPLETION. Time minus request {req[5]} s = one RTT (this file: {float(ans[5])-float(req[5]):.4f} s)"),
                  (int(puback_ans[0]), "gateway's PUBACK of the answer: QoS 1 handshake in the other direction (transport only)")]
        else:
            c += [(int(req[0]), "broker forwards the request to B, QoS 1 (B's own CONNECT was before this capture, so no password here)"),
                  (int(puback_req[0]), "B's PUBACK: B's MQTT client received the request (transport), still not the verdict/completion"),
                  (int(ans[0]), f"B's application publishes the answer = COMPLETION on B's side ({float(ans[5])-float(req[5]):.4f} s after the forward)"),
                  (int(puback_ans[0]), "broker's PUBACK of B's answer: the broker accepted it (the ESP32 library waits for this inside publish)")]
        ct.annotate(raw, out, c, f"S7 capture 5 mqtt_qos1 {side}; firmware station_b 75c16fa; campaign cap_mqtt_q1; test user captest")
        print(side, "annotated", [x[0] for x in c], "same packets as raw:", ct.check_same_packets(raw, out))


if len(sys.argv) > 1 and sys.argv[1] == "annotate":
    annotate()
else:
    capture()
