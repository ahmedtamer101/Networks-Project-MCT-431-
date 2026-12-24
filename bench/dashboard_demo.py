"""Operator dashboard with FAKE data: test the web page with no boards, no COM ports and no broker.

  python bench/dashboard_demo.py            then open http://127.0.0.1:8090

What is real here: the page (gateway/s7gw/static/index.html), its HTTP + WebSocket routes (web.py)
and the command checks (opcmd.Operator), so a bad command is refused exactly as in the real gateway.
What is fake: the gateway core and the benchmark behind them. Parts, verdicts, heartbeats and
benchmark numbers are made up by a random generator. They are NOT measurements, are never written
to a file, and the page shows a "DEMO - FAKE DATA" banner the whole time. The fake verdict is random,
NOT the (part_id + K) mod N rule: in the real system only station B computes verdicts (Req. III).

Extra demo-only commands, to try the fault displays (in a second terminal):
  curl -X POST http://127.0.0.1:8090/demo/b_silent     B stops its heartbeats (stale -> Fault if a batch runs)
  curl -X POST http://127.0.0.1:8090/demo/a_silent     the same for A
  curl -X POST http://127.0.0.1:8090/demo/heal         both send heartbeats again
  curl -X POST http://127.0.0.1:8090/demo/fault        Fault now ("demo fault")
Press Ctrl+C to stop."""
import argparse
import asyncio
import json
import os
import random
import sys
import time
from collections import deque

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "gateway"))

from aiohttp import web  # noqa: E402

from s7gw.bench.campaign import plan_specs  # noqa: E402
from s7gw.core import FAULT, IDLE, PAUSED, RUNNING, Rejected  # noqa: E402
from s7gw.eventlog import EventLog  # noqa: E402
from s7gw.opcmd import Operator  # noqa: E402
from s7gw.web import broadcast, make_app  # noqa: E402

HB_TIMEOUT_S = 3.0


class FakePeer:
    def __init__(self, name):
        self.name = name
        self.last_hb = time.perf_counter()
        self.silent = False

    def healthy(self):
        return self.last_hb is not None and time.perf_counter() - self.last_hb <= HB_TIMEOUT_S

    def hb_age_ms(self):
        return None if self.last_hb is None else int((time.perf_counter() - self.last_hb) * 1000)


class FakeCfg:
    queue_capacity = 16


class FakeGateway:
    """Same public surface as core.Gateway, as far as opcmd.Operator and the page use it."""

    def __init__(self, log, rng, fail_share):
        self.log, self.rng, self.fail_share = log, rng, fail_share
        self.cfg = FakeCfg()
        self.a, self.b = FakePeer("A"), FakePeer("B")
        self.state, self.fault_reason = IDLE, None
        self.results, self.batch_no = [], 0
        self.queue = deque()
        self.target = self.produced = self.inspected = self.accepted = self.rejected = 0
        self.tasks = set()

    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)

    def status(self):
        return {"state": self.state, "fault": self.fault_reason,
                "batch": {"target": self.target, "produced": self.produced, "inspected": self.inspected,
                          "accepted": self.accepted, "rejected": self.rejected},
                "queue": {"depth": len(self.queue), "capacity": self.cfg.queue_capacity},
                "a": {"conn": self.a.healthy(), "hb_age_ms": self.a.hb_age_ms()},
                "b": {"conn": self.b.healthy(), "hb_age_ms": self.b.hb_age_ms()}}

    def active(self):
        return self.state in (RUNNING, PAUSED)

    def set_state(self, new):
        if new != self.state:
            self.log.say(f"STATE {self.state} -> {new}")
            self.state = new

    def fault(self, reason):
        if self.state != FAULT:
            self.fault_reason = reason
            self.log.say(f"FAULT: {reason}")
            self.set_state(FAULT)

    async def heartbeats(self):
        while True:
            await asyncio.sleep(1.0)
            for p in (self.a, self.b):
                if not p.silent:
                    p.last_hb = time.perf_counter()
            for p in (self.a, self.b):
                if self.active() and not p.healthy():
                    self.fault(f"station {p.name} disconnected")

    async def start_batch(self, target, cycle_ms, inspect_ms, N, K):
        if self.state != IDLE:
            raise Rejected(f"bad_state ({self.state})")
        end = time.perf_counter() + 2.0
        while not (self.a.healthy() and self.b.healthy()):
            if time.perf_counter() > end:
                raise TimeoutError(f"devices not ready: A={self.a.healthy()} B={self.b.healthy()}")
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.15)  # the real gateway sends set_rule / set_inspect_ms / set_cycle_ms first
        self.batch_no += 1
        self.results = []
        self.queue.clear()
        self.fault_reason = None
        self.target = target
        self.produced = self.inspected = self.accepted = self.rejected = 0
        self.set_state(RUNNING)
        base = 1000 * self.batch_no
        self.spawn(self._produce(self.batch_no, base, target, cycle_ms / 1000))
        self.spawn(self._inspect(self.batch_no, inspect_ms / 1000))

    async def _produce(self, batch, base, target, cycle_s):
        for pid in range(1, target + 1):
            await asyncio.sleep(cycle_s)
            while self.state == PAUSED or len(self.queue) >= self.cfg.queue_capacity:  # full queue: block
                if batch != self.batch_no or not self.active():
                    return
                await asyncio.sleep(0.05)
            if batch != self.batch_no or not self.active():
                return
            self.queue.append((base + pid, pid))
            self.produced += 1

    async def _inspect(self, batch, inspect_s):
        while batch == self.batch_no and self.active():
            if self.state != RUNNING or not self.queue:
                await asyncio.sleep(0.01)
                continue
            jid, pid = self.queue.popleft()
            await asyncio.sleep(inspect_s)
            if batch != self.batch_no or not self.active():
                return
            verdict = "FAIL" if self.rng.random() < self.fail_share else "PASS"  # FAKE, random
            self.inspected += 1
            if verdict == "PASS":
                self.accepted += 1
            else:
                self.rejected += 1
            self.results.append((jid, pid, verdict))
            if self.inspected == self.target:
                self.log.say(f"BATCH COMPLETE (fake): accepted={self.accepted} rejected={self.rejected}")
                self.set_state(IDLE)

    async def pause(self):
        if self.state != RUNNING:
            raise Rejected(f"bad_state ({self.state})")
        self.set_state(PAUSED)

    async def resume(self):
        if self.state != PAUSED:
            raise Rejected(f"bad_state ({self.state})")
        self.set_state(RUNNING)

    async def stop(self):
        if self.state == IDLE:
            raise Rejected("bad_state (Idle)")
        self.batch_no += 1
        self.queue.clear()
        self.fault_reason = None
        self.set_state(IDLE)
        return "demo: stopped"


class FakeBench:
    """Same status() shape as bench.manager.BenchManager. Every number it shows is random."""

    def __init__(self, rng, speed):
        self.rng, self.speed = rng, speed
        self.task, self.stopping = None, False
        self.campaign = self.progress = self.message = None
        self.history = deque(maxlen=12)

    @property
    def running(self):
        return self.task is not None and not self.task.done()

    def status(self):
        p = self.progress
        return {"state": ("stopping" if self.stopping else "running") if self.running else "idle",
                "campaign": self.campaign, "message": self.message,
                "progress": None if p is None else dict(p, counts=dict(p["counts"])),
                "history": list(self.history)}

    def start(self, name, plan):
        if self.running:
            raise RuntimeError("a benchmark is already running")
        self.stopping = False
        self.campaign, self.progress, self.message = name, None, "starting"
        self.task = asyncio.create_task(self._run(plan_specs(plan)))

    def start_single(self, protocol, payload_len, rate, count, fault):
        from s7gw.bench.campaign import make_plan
        name = "single_demo"
        self.start(name, make_plan(protocols=[protocol], sizes=[payload_len], rates=[rate], reps=1,
                                   count=count, faults=[fault]))
        return name

    def stop(self):
        self.stopping = True

    async def _run(self, specs):
        done = 0
        for i, spec in enumerate(specs, 1):
            counts = {"ok": 0, "missing": 0, "corrupted": 0}
            self.progress = {"index": i, "total": len(specs), "key": spec.key, "count": spec.count,
                             "sent": 0, "counts": counts, "last_rtt_ms": None}
            rtts = []
            for seq in range(spec.count):
                if self.stopping:
                    break
                await asyncio.sleep(1 / (spec.rate * self.speed))
                r = self.rng.random()
                bad = spec.fault != "none" and seq % 25 == 24
                status = "missing" if bad and r < 0.5 else "corrupted" if bad else "ok"
                counts[status] += 1
                rtt = self.rng.uniform(5, 40) if status == "ok" else None
                if rtt is not None:
                    rtts.append(rtt)
                self.progress = dict(self.progress, sent=seq + 1, counts=dict(counts), last_rtt_ms=rtt)
            if self.stopping:
                break
            rtts.sort()
            self.history.appendleft({
                "key": spec.key, "ok": counts["ok"], "n": spec.count, "missing": counts["missing"],
                "corrupted": counts["corrupted"], "duplicate": 0, "late": 0,
                "rtt_median_ms": round(rtts[len(rtts) // 2], 3) if rtts else None,
                "rtt_p95_ms": round(rtts[int(len(rtts) * 0.95) - 1], 3) if rtts else None,
                "achieved_rate_msg_s": round(spec.rate * self.rng.uniform(0.97, 1.0), 2),
                "recovery_mean_s": round(self.rng.uniform(1, 4), 3) if spec.fault == "disconnect" else None})
            done += 1
        self.message = f"{'stopped' if self.stopping else 'finished'} (DEMO, nothing saved): {done} runs"
        self.stopping = False


class DemoOperator(Operator):
    def full_status(self):
        s = super().full_status()
        s["demo"] = True     # the page shows a "fake data" banner
        return s


def status_key(st):
    s = json.loads(json.dumps(st))
    s.pop("ts_ms", None)
    for d in ("a", "b"):
        s[d].pop("hb_age_ms", None)
    if s.get("bench"):
        s["bench"].pop("progress", None)
    return json.dumps(s, sort_keys=True)


async def broadcaster(app, op):
    """The same rule as server.broadcaster: status on every change and at least every 1 s."""
    last_key, last_t = None, 0.0
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(0.2)
        st = op.full_status()
        key, now = status_key(st), loop.time()
        if key != last_key or now - last_t >= 1.0:
            last_key, last_t = key, now
            await broadcast(app, {"type": "status", **st})
        for ev in op.new_events():
            await broadcast(app, {"type": "event", **ev})


async def main():
    p = argparse.ArgumentParser(description="operator page with FAKE data (no devices)")
    p.add_argument("--port", type=int, default=8090)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--fail-share", type=float, default=0.2, help="share of random FAIL verdicts")
    p.add_argument("--bench-speed", type=float, default=10.0, help="fake benchmark runs this many times faster")
    a = p.parse_args()
    rng = random.Random(a.seed)
    log = EventLog(None)                  # console only: no file is written
    gw = FakeGateway(log, rng, a.fail_share)
    op = DemoOperator(gw, log, EventLog(None, echo=False), token=None, bench=FakeBench(rng, a.bench_speed))
    app = make_app(op)

    async def demo(request):
        what = request.match_info["what"]
        if what in ("a_silent", "b_silent"):
            getattr(gw, what[0]).silent = True
        elif what == "heal":
            gw.a.silent = gw.b.silent = False
        elif what == "fault":
            gw.fault("demo fault (triggered by hand)")
        else:
            return web.json_response({"ok": False, "error": "unknown demo action"}, status=404)
        log.say(f"demo action: {what}")
        return web.json_response({"ok": True})

    app.router.add_post("/demo/{what}", demo)
    tasks = [asyncio.create_task(gw.heartbeats()), asyncio.create_task(broadcaster(app, op))]
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", a.port).start()   # this PC only
    log.say(f"DEMO with FAKE data: http://127.0.0.1:{a.port}   (Ctrl+C to stop)")
    try:
        await asyncio.Event().wait()
    finally:
        for t in tasks:
            t.cancel()
        await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("stopped")
