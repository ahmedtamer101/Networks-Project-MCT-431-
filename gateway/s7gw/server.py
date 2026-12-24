"""Gateway server: the production core + operator web page (HTTP/WebSocket) + MQTT operator interface.

Run from the gateway/ folder:
  python -m s7gw.server --serial COM6 --b-host station-b.local
Then open http://localhost:8080 (or http://192.168.137.1:8080 from another laptop on the hotspot).
Batch settings (size, N, K, cycle time, inspection time) are typed on the page or sent over MQTT.
In Benchmarking mode the page also starts benchmark runs (docs/benchmark.md).
UNTESTED (branch bonus-untested): --encrypt-b encrypts the production link to B (off by default)."""
import argparse
import asyncio
import json
import os
import sys
from datetime import datetime

from aiohttp import web

from . import prodcrypt, secrets_file
from .bench.campaign import BenchEnv
from .bench.manager import BenchManager
from .config import Config
from .core import Gateway
from .eventlog import EventLog
from .ids import IdAllocator
from .links import SerialLink, TcpLink
from .mqttif import MqttBridge
from .opcmd import Operator
from .web import make_app, broadcast


def parse_args():
    p = argparse.ArgumentParser(description="S7 gateway server (web page + MQTT)")
    p.add_argument("--serial", default="COM6", help="USB serial port of station A")
    p.add_argument("--b-host", default="station-b.local", help="station B hostname or IP")
    p.add_argument("--b-port", type=int, default=5000)
    p.add_argument("--http-host", default="0.0.0.0", help="0.0.0.0 = reachable from other laptops")
    p.add_argument("--http-port", type=int, default=8080)
    p.add_argument("--queue-cap", type=int, default=16)
    p.add_argument("--secrets", default=None, help="path to secrets.json (default gateway/secrets.json)")
    p.add_argument("--mqtt-host", default=None, help="broker address (default: from secrets.json)")
    p.add_argument("--mqtt-port", type=int, default=None, help="broker port (default: from secrets.json)")
    p.add_argument("--no-mqtt", action="store_true", help="web page only")
    p.add_argument("--no-devices", action="store_true", help="do not open A/B links (page and MQTT checks only)")
    p.add_argument("--log-dir", default=None, help="default results/logs")
    p.add_argument("--encrypt-b", action="store_true",
                   help="UNTESTED: encrypt the production link to B (needs prod_key in secrets.json and PROD_ENCRYPT=1 in B)")
    p.add_argument("--modbus-poll-ms", type=float, default=10.0, help="benchmark: Modbus poll interval")
    return p.parse_args()


def status_key(st: dict) -> str:
    """The status without the parts that change every tick (time, heartbeat ages)."""
    s = json.loads(json.dumps(st))
    s.pop("ts_ms", None)
    for d in ("a", "b"):
        s[d].pop("hb_age_ms", None)
    if s.get("bench"):
        s["bench"].pop("progress", None)   # changes every message: sent with the 1 s update instead
    return json.dumps(s, sort_keys=True)


async def broadcaster(app, op, mqtt):
    last_key, last_t = None, 0.0
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(0.2)
        st = op.full_status()
        key, now = status_key(st), loop.time()
        changed = key != last_key
        if changed or now - last_t >= 1.0:           # on every change and at least every 1 s
            last_key, last_t = key, now
            await broadcast(app, {"type": "status", **st})
            if mqtt:
                mqtt.publish_status(st)
        for ev in op.new_events():
            await broadcast(app, {"type": "event", **ev})
            if mqtt:
                mqtt.publish_event(ev)


async def main():
    a = parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(os.path.dirname(here))
    log_dir = a.log_dir or os.path.join(root, "results", "logs")
    os.makedirs(log_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log = EventLog(os.path.join(log_dir, f"{stamp}_gateway.jsonl"))
    cmdlog = EventLog(os.path.join(log_dir, f"{stamp}_operator_cmds.jsonl"), echo=False)
    cfg = Config(queue_capacity=a.queue_cap)
    gw = Gateway(cfg, log, IdAllocator(os.path.join(root, "gateway", "state", "ids.json")))
    log.write("gw", "evt", event="run_config", args=vars(a), cfg=cfg.__dict__)
    log.say(f"gateway log: {log.f.name}")
    log.say(f"operator command log (accepted + rejected): {cmdlog.f.name}")

    secrets = secrets_file.load(a.secrets)
    b_key = None
    if a.encrypt_b:  # UNTESTED. Stop rather than silently fall back to plaintext.
        try:
            b_key = prodcrypt.load_key(secrets)
        except ValueError as e:
            log.say(f"--encrypt-b: {e}")
            raise SystemExit(2)
        log.say("production link to B: ENCRYPTED (AES-128-GCM, UNTESTED). Benchmark ports stay plaintext.")
    bench_mqtt = None
    if secrets:
        m = secrets["mqtt"]
        bench_mqtt = {"host": a.mqtt_host or m.get("host", "127.0.0.1"), "port": a.mqtt_port or m["port"],
                      "user": "gateway", "password": m["users"]["gateway"]}
    bench = None
    if not a.no_devices:
        serial_link = SerialLink(a.serial, cfg.serial_baud, log, gw.a.on_msg, gw.a.link_down, retry_s=cfg.serial_retry_s)
        env = BenchEnv(root, log, serial_link, a.b_host, bench_mqtt, gw.a, gw.b, a.modbus_poll_ms)
        bench = BenchManager(env, log)
    op = Operator(gw, log, cmdlog, token=secrets["token"] if secrets else None, bench=bench)
    if secrets is None:
        log.say("no gateway/secrets.json: MQTT commands are OFF (run: python mosquitto/make_users.py)")

    bg = []
    if not a.no_devices:
        gw.a.link = serial_link
        gw.b.link = TcpLink(a.b_host, a.b_port, log, gw.b.on_msg, gw.b.link_down, retry_s=cfg.tcp_retry_s,
                            crypto_key=b_key)
        await gw.a.link.start()
        await gw.b.link.start()
    bg += [asyncio.create_task(gw.monitor()), asyncio.create_task(gw.dispatcher())]

    mqtt = None
    if secrets and not a.no_mqtt:
        m = secrets["mqtt"]
        mqtt = MqttBridge(asyncio.get_running_loop(), log, op, a.mqtt_host or m.get("host", "127.0.0.1"), a.mqtt_port or m["port"],
                          "gateway", m["users"]["gateway"])
        mqtt.start()

    app = make_app(op)
    bg.append(asyncio.create_task(broadcaster(app, op, mqtt)))
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, a.http_host, a.http_port).start()
    log.say(f"web page: http://localhost:{a.http_port}  (other laptops: http://<this PC's hotspot IP>:{a.http_port})")
    try:
        await asyncio.Event().wait()           # run until Ctrl+C
    finally:
        if bench and bench.running:
            bench.stop()
            await asyncio.gather(bench.task, return_exceptions=True)
        for t in bg:
            t.cancel()
        if mqtt:
            mqtt.stop()
        await runner.cleanup()
        if not a.no_devices:
            gw.a.link.stop()
            gw.b.link.stop()
            await asyncio.gather(*bg, gw.b.link._task, return_exceptions=True)
        log.close()
        cmdlog.close()


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("stopped")
