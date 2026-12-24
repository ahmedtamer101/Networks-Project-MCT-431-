"""PROTOTYPE, not integrated. Laptop side of the two-network ping/reply test.

  python ping_reply.py [--port COM6] [--count 50]

The laptop (on its own Wi-Fi) sends "ping <seq>" to the board (on a phone hotspot) through a public MQTT
broker over TLS and times each reply on the laptop's monotonic clock. One request at a time.
The board's USB port is only READ, to learn its IP address; no message goes over the cable.
Wi-Fi names and passwords are never printed or saved. Results go to results/."""
import argparse
import csv
import ipaddress
import os
import re
import secrets
import statistics
import subprocess
import threading
import time
from datetime import datetime

import paho.mqtt.client as mqtt
import serial

HERE = os.path.dirname(os.path.abspath(__file__))
INC = os.path.join(HERE, "sketch", "include")
DEADLINE_S = 5.0


def define(path, name):
    with open(path, encoding="utf-8") as f:
        m = re.search(r'^\s*#define\s+' + name + r'\s+"?([^"\r\n]*)"?', f.read(), re.M)
    if not m:
        raise SystemExit(f"{name} is missing in {os.path.basename(path)}")
    return m.group(1).strip()


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=30).stdout


def laptop_wifi():
    out = run(["powershell", "-NoProfile", "-Command",
               "$c = Get-NetIPConfiguration -InterfaceAlias 'Wi-Fi'; "
               "'{0} {1} {2}' -f $c.IPv4Address.IPAddress, $c.IPv4Address.PrefixLength, $c.IPv4DefaultGateway.NextHop"])
    ip, prefix, gw = out.split()
    ssid = re.search(r"^\s*SSID\s*:\s*(.*?)\s*$", run(["netsh", "wlan", "show", "interfaces"]), re.M)
    return ip, int(prefix), gw, ssid.group(1) if ssid else None


def answers_ping(ip):
    # Windows also prints a "reply" for "unreachable"; only a line with TTL= is a real answer.
    return sum("TTL=" in line for line in run(["ping", "-n", "3", "-w", "1000", ip]).splitlines())


def board_info(port, timeout=30):
    s = serial.Serial()
    s.port, s.baudrate, s.timeout = port, 115200, 1
    s.dtr = False
    s.rts = False
    s.open()
    end, last = time.time() + timeout, ""
    try:
        while time.time() < end:
            line = s.readline().decode("utf-8", "replace").strip()
            if line:
                last = line
            m = re.match(r"NET ip=(\S+) mask=(\S+) gw=(\S+) rssi=(-?\d+) mqtt=1", line)
            if m:
                return m.group(1), m.group(2), m.group(3), int(m.group(4))
    finally:
        s.close()
    raise SystemExit(f"board not ready on {port} (no 'NET ... mqtt=1' line). Last line: {last}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM6")
    ap.add_argument("--count", type=int, default=50)
    ap.add_argument("--interval", type=float, default=0.5, help="seconds between pings (requested)")
    a = ap.parse_args()
    config, sec = os.path.join(INC, "config.h"), os.path.join(INC, "secrets.h")
    host, port = define(config, "BROKER_HOST"), int(define(config, "BROKER_PORT"))
    topic, board_ssid = define(sec, "TOPIC"), define(sec, "WIFI_SSID")
    if board_ssid.startswith("YOUR_") or define(sec, "WIFI_PASS").startswith("YOUR_"):
        raise SystemExit("secrets.h still has the placeholder name or password: fill it in first")

    lines = []

    def say(text):
        print(text, flush=True)
        lines.append(text)

    ip_l, prefix_l, gw_l, ssid_l = laptop_wifi()
    ip_b, mask_b, gw_b, rssi = board_info(a.port)
    net_l = ipaddress.ip_network(f"{ip_l}/{prefix_l}", strict=False)
    net_b = ipaddress.ip_network(f"{ip_b}/{mask_b}", strict=False)
    control, direct = answers_ping(gw_l), answers_ping(ip_b)
    commit = run(["git", "-C", HERE, "rev-parse", "--short=7", "HEAD"]).strip()
    if run(["git", "-C", HERE, "status", "--porcelain", "--untracked-files=no", "--", "."]).strip():
        commit += "-dirty"
    say("PROTOTYPE, not integrated with the production system")
    say(f"date {datetime.now().isoformat(timespec='seconds')}  commit {commit}  broker {host}:{port} (TLS, verified)  QoS 0")
    say(f"laptop Wi-Fi: {ip_l}/{prefix_l}  gateway {gw_l}  network {net_l}")
    say(f"board  Wi-Fi: {ip_b}/{net_b.prefixlen}  gateway {gw_b}  network {net_b}  RSSI {rssi} dBm")
    say(f"IP networks differ: {not net_l.overlaps(net_b)}")
    say(f"Wi-Fi names differ (compared, not recorded): {ssid_l != board_ssid if ssid_l else 'unknown'}")
    say(f"direct ping laptop -> board IP: {direct} of 3 answered (control, laptop -> its own gateway: {control} of 3)")

    got, lock = {}, threading.Condition()
    ready = threading.Event()

    def on_connect(c, u, flags, rc, props=None):
        if not rc.is_failure:
            c.subscribe(topic + "/reply", 0)

    def on_message(c, u, m):
        t = time.perf_counter()
        text = m.payload.decode("utf-8", "replace")
        if text.startswith("pong "):
            with lock:
                got.setdefault(text[5:], t)
                lock.notify_all()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="s7proto-" + secrets.token_hex(4))
    client.tls_set()  # system certificate store, certificate and host name are checked
    client.on_connect, client.on_message = on_connect, on_message
    client.on_subscribe = lambda *args: ready.set()
    client.connect(host, port, 30)
    client.loop_start()
    if not ready.wait(15):
        raise SystemExit("laptop could not connect/subscribe to the broker")

    run_id, rows = secrets.token_hex(3), []
    start = time.perf_counter()
    for seq in range(a.count):
        due = start + seq * a.interval
        time.sleep(max(0.0, due - time.perf_counter()))
        key = f"{run_id}-{seq}"
        t0 = time.perf_counter()
        client.publish(topic + "/ping", "ping " + key, qos=0)
        with lock:
            lock.wait_for(lambda: key in got, DEADLINE_S)
            t1 = got.get(key)
        rows.append((seq, "ok" if t1 else "missing", round((t1 - t0) * 1000, 3) if t1 else ""))
    took = time.perf_counter() - start
    client.disconnect()
    client.loop_stop()

    rtt = sorted(r[2] for r in rows if r[1] == "ok")
    say(f"pings {a.count}, ok {len(rtt)}, missing {a.count - len(rtt)}, deadline {DEADLINE_S:.0f} s, "
        f"requested {1 / a.interval:.1f} /s, achieved {a.count / took:.2f} /s")
    if rtt:
        p95 = rtt[max(0, -(-95 * len(rtt) // 100) - 1)]
        say(f"RTT ms: mean {statistics.mean(rtt):.1f}  median {statistics.median(rtt):.1f}  p95 {p95:.1f}  "
            f"min {rtt[0]:.1f}  max {rtt[-1]:.1f}")

    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    stem = os.path.join(HERE, "results", datetime.now().strftime("%Y%m%d_%H%M%S"))
    with open(stem + "_rtt.csv", "w", encoding="utf-8", newline="") as f:
        f.writelines("# " + x + "\n" for x in lines)
        w = csv.writer(f)
        w.writerow(["seq", "status", "rtt_ms"])
        w.writerows(rows)
    say(f"saved {os.path.relpath(stem + '_rtt.csv', HERE)}")
    return 0 if len(rtt) == a.count and not net_l.overlaps(net_b) else 1


if __name__ == "__main__":
    raise SystemExit(main())
