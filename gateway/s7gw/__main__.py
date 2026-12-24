"""Run one production batch from the command line.

Example:
  python -m s7gw --serial COM6 --b-host station-b.local --target 20 --cycle-ms 500 --inspect-ms 300 --N 7 --K 3
Run it from the gateway/ folder (so Python finds s7gw and s7proto).
UNTESTED (branch bonus-untested): --encrypt-b encrypts the production link to B (off by default)."""
import argparse
import asyncio
import os
import sys
import time
from datetime import datetime

from . import prodcrypt, secrets_file
from .config import Config
from .core import Gateway, Rejected, LinkDown, NoAck, NoCompletion, FAULT, RUNNING, PAUSED
from .eventlog import EventLog
from .ids import IdAllocator
from .links import SerialLink, TcpLink


def parse_args():
    p = argparse.ArgumentParser(description="S7 production gateway (one batch)")
    p.add_argument("--serial", default="COM6", help="USB serial port of station A")
    p.add_argument("--b-host", default="station-b.local", help="station B hostname or IP")
    p.add_argument("--b-port", type=int, default=5000)
    p.add_argument("--target", type=int, required=True, help="parts in the batch (1..65535)")
    p.add_argument("--cycle-ms", type=int, required=True, help="production cycle time (10..60000)")
    p.add_argument("--inspect-ms", type=int, required=True, help="inspection time (0..60000)")
    p.add_argument("--N", type=int, required=True, help="rule: reject when (part_id + K) mod N == 0")
    p.add_argument("--K", type=int, required=True)
    p.add_argument("--queue-cap", type=int, default=16)
    p.add_argument("--log", default=None, help="event log file (default results/logs/<time>_gateway.jsonl)")
    p.add_argument("--pause-at", type=float, default=None, help="test: pause after this many seconds")
    p.add_argument("--resume-after", type=float, default=3.0, help="test: resume this long after the pause")
    p.add_argument("--max-seconds", type=float, default=600)
    p.add_argument("--encrypt-b", action="store_true",
                   help="UNTESTED: encrypt the production link to B (needs prod_key in secrets.json and PROD_ENCRYPT=1 in B)")
    return p.parse_args()


async def main():
    a = parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(os.path.dirname(here))
    log_path = a.log or os.path.join(root, "results", "logs", datetime.now().strftime("%Y%m%d_%H%M%S") + "_gateway.jsonl")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    log = EventLog(log_path)
    cfg = Config(queue_capacity=a.queue_cap)
    gw = Gateway(cfg, log, IdAllocator(os.path.join(root, "gateway", "state", "ids.json")))
    log.write("gw", "evt", event="run_config", args=vars(a), cfg=cfg.__dict__)
    log.say(f"log file: {log_path}")

    gw.a.link = SerialLink(a.serial, cfg.serial_baud, log, gw.a.on_msg, gw.a.link_down, retry_s=cfg.serial_retry_s)
    b_key = None
    if a.encrypt_b:  # UNTESTED. Stop rather than silently fall back to plaintext.
        try:
            b_key = prodcrypt.load_key(secrets_file.load())
        except ValueError as e:
            log.say(f"--encrypt-b: {e}")
            log.close()
            return 2
        log.say("production link to B: ENCRYPTED (AES-128-GCM, UNTESTED)")
    gw.b.link = TcpLink(a.b_host, a.b_port, log, gw.b.on_msg, gw.b.link_down, retry_s=cfg.tcp_retry_s,
                        crypto_key=b_key)
    await gw.a.link.start()
    await gw.b.link.start()
    bg = [asyncio.create_task(gw.monitor()), asyncio.create_task(gw.dispatcher())]

    async def ticker():
        while True:
            await asyncio.sleep(1.0)
            s = gw.status()
            b = s["batch"]
            log.say(f"{s['state']:7} produced={b['produced']} inspected={b['inspected']} PASS={b['accepted']} FAIL={b['rejected']} "
                    f"queue={s['queue']['depth']}/{s['queue']['capacity']} A_hb={s['a']['hb_age_ms']}ms B_hb={s['b']['hb_age_ms']}ms")
    bg.append(asyncio.create_task(ticker()))

    async def pause_test():
        await asyncio.sleep(a.pause_at)
        if gw.state == RUNNING:
            await gw.pause()
            await asyncio.sleep(a.resume_after)
            await gw.resume()
    if a.pause_at is not None:
        bg.append(asyncio.create_task(pause_test()))

    code = 0
    try:
        log.say("waiting for A (serial) and B (Wi-Fi TCP) heartbeats ...")
        await gw.start_batch(a.target, a.cycle_ms, a.inspect_ms, a.N, a.K)
        await asyncio.wait_for(gw.batch_done.wait(), a.max_seconds)
        if gw.state == FAULT:
            log.say(f"RESULT: FAULT - {gw.fault_reason}")
            code = 2
        else:
            b = gw.status()["batch"]
            log.say(f"RESULT: complete. target={b['target']} inspected={b['inspected']} accepted(PASS)={b['accepted']} rejected(FAIL)={b['rejected']}")
            log.say(f"queue_full events (production blocked): {gw.queue_full_count}")
    except (Rejected, NoAck, NoCompletion, LinkDown, TimeoutError, asyncio.TimeoutError) as e:
        log.say(f"ERROR: {type(e).__name__}: {e}")
        code = 1
    finally:
        for t in bg:
            t.cancel()
        gw.a.link.stop()
        gw.b.link.stop()
        await asyncio.gather(*bg, gw.b.link._task, return_exceptions=True)  # let tasks end before the log closes
        log.close()
    return code


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
