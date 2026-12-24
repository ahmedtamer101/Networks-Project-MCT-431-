"""Benchmark from the command line (the web page's Benchmarking mode runs the same code).
Run from the gateway/ folder, with the gateway SERVER STOPPED (both want the COM port):

  python -m s7gw.bench --campaign smoke_1 --preset smoke          6 protocols x 20 messages
  python -m s7gw.bench --campaign main --preset normal            the full matrix (108 runs). Resumable:
                                                                  run the SAME command again after a stop.
  python -m s7gw.bench --campaign faults --preset fault           controlled faults, every protocol
  python -m s7gw.bench --campaign try --protocols tcp udp --sizes 64 --rates 10 --reps 1 --count 50

Ctrl+C stops after the current message; the unfinished run is not saved and is redone on resume."""
import argparse
import asyncio
import os
import sys
import threading
import time
from datetime import datetime

from .. import secrets_file
from ..config import Config
from ..core import Gateway
from ..eventlog import EventLog
from ..ids import IdAllocator
from ..links import SerialLink, TcpLink
from .campaign import BenchEnv, Campaign, make_plan, run_campaign, PRESETS
from .runner import FAULTS
from .transports import PROTOCOLS


def parse_args():
    p = argparse.ArgumentParser(description="S7 benchmark (6 protocols, ATR echo, stop-and-wait)")
    p.add_argument("--campaign", required=True, help="folder name under results/bench (letters, digits, _ -)")
    p.add_argument("--preset", choices=sorted(PRESETS), help="a ready-made plan")
    p.add_argument("--protocols", nargs="+", choices=PROTOCOLS)
    p.add_argument("--sizes", nargs="+", type=int, choices=(16, 64, 128))
    p.add_argument("--rates", nargs="+", type=int)
    p.add_argument("--reps", type=int)
    p.add_argument("--first-rep", type=int, help="run only repetitions FIRST_REP..reps (use a new campaign name)")
    p.add_argument("--count", type=int)
    p.add_argument("--faults", nargs="+", choices=FAULTS)
    p.add_argument("--fault-first", type=int)
    p.add_argument("--fault-every", type=int)
    p.add_argument("--deadline-ms", type=int, help="answer deadline per request (default 1000)")
    p.add_argument("--serial", default="COM6", help="USB serial port of station A")
    p.add_argument("--b-host", default="station-b.local", help="station B hostname or IP")
    p.add_argument("--modbus-poll-ms", type=float, default=10.0)
    return p.parse_args()


async def main():
    a = parse_args()
    if not a.preset and not a.protocols:
        print("give --preset or --protocols ...")
        return 1
    over = dict(protocols=a.protocols, sizes=a.sizes, rates=a.rates, reps=a.reps, first_rep=a.first_rep,
                count=a.count, faults=a.faults,
                fault_first=a.fault_first, fault_every=a.fault_every, deadline_ms=a.deadline_ms)
    if not a.preset:
        over = {**dict(sizes=[64], rates=[10], reps=1, count=20, faults=["none"]), **{k: v for k, v in over.items() if v is not None}}
    plan = make_plan(a.preset, **over)

    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(os.path.dirname(os.path.dirname(here)))
    log_dir = os.path.join(root, "results", "logs")
    os.makedirs(log_dir, exist_ok=True)
    log = EventLog(os.path.join(log_dir, datetime.now().strftime("%Y%m%d_%H%M%S") + f"_bench_{a.campaign}.jsonl"))
    log.say(f"log file: {log.f.name}")
    cfg = Config()
    gw = Gateway(cfg, log, IdAllocator(os.path.join(root, "gateway", "state", "ids.json")))
    # The production links stay open: they carry the heartbeats (firmware commit, B's RSSI).
    serial_link = SerialLink(a.serial, cfg.serial_baud, log, gw.a.on_msg, gw.a.link_down, retry_s=cfg.serial_retry_s)
    gw.a.link = serial_link
    gw.b.link = TcpLink(a.b_host, 5000, log, gw.b.on_msg, gw.b.link_down, retry_s=cfg.tcp_retry_s)
    await serial_link.start()
    await gw.b.link.start()

    sec = secrets_file.load()
    mqtt = None
    if sec:
        m = sec["mqtt"]
        mqtt = {"host": m.get("host", "127.0.0.1"), "port": m["port"], "user": "gateway",
                "password": m["users"]["gateway"]}
        # For Wireshark captures only: log in as a throwaway test user, so the real password
        # never appears in a capture (MQTT sends it in clear text). See docs/wireshark_captures.md.
        if os.environ.get("S7_MQTT_USER") and os.environ.get("S7_MQTT_PASS"):
            mqtt["user"], mqtt["password"] = os.environ["S7_MQTT_USER"], os.environ["S7_MQTT_PASS"]
    env = BenchEnv(root, log, serial_link, a.b_host, mqtt, gw.a, gw.b, a.modbus_poll_ms)
    campaign = Campaign(env, a.campaign, plan)

    need_a = "serial" in plan["protocols"]
    need_b = any(p != "serial" for p in plan["protocols"])
    end = time.perf_counter() + 8.0
    while time.perf_counter() < end and not ((not need_a or gw.a.hb_msg) and (not need_b or gw.b.hb_msg)):
        await asyncio.sleep(0.1)
    log.say(f"heartbeats: A {'fw ' + str(gw.a.hb_msg.get('fw')) if gw.a.hb_msg else 'NONE'}, "
            f"B {'fw ' + str(gw.b.hb_msg.get('fw')) + ', RSSI ' + str(gw.b.hb_msg.get('rssi')) + ' dBm' if gw.b.hb_msg else 'NONE'}")

    stop = threading.Event()
    worker = threading.Thread(target=run_campaign, args=(env, campaign, stop), daemon=True)
    worker.start()
    try:
        while worker.is_alive():
            await asyncio.sleep(0.2)
    except (asyncio.CancelledError, KeyboardInterrupt):
        stop.set()
        log.say("stopping after the current message ...")
        worker.join(40)  # the run in progress is dropped (not saved); wait so the log stays open for it
        raise
    finally:
        left = len(campaign.pending())
        log.say(f"campaign '{a.campaign}': {len(campaign.specs()) - left} of {len(campaign.specs())} runs saved, "
                f"{left} to do. Summary: {campaign.summary_path}")
        serial_link.stop()
        gw.b.link.stop()
        await asyncio.gather(gw.b.link._task, return_exceptions=True)
        await asyncio.sleep(0.1)
        log.close()
    return 0 if not campaign.pending() else 3


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("stopped (resume with the same command)")
        sys.exit(130)
