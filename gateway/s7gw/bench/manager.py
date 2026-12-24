"""Benchmark control for the gateway server (web page / MQTT 'bench_*' commands).
The campaign itself runs in a worker thread (asyncio.to_thread), so the web page, MQTT status and
production heartbeat monitoring keep working while it runs."""
import asyncio
import threading
from collections import deque
from datetime import datetime

from .campaign import Campaign, make_plan, run_campaign


class BenchManager:
    def __init__(self, env, log):
        self.env, self.log = env, log
        self.stop_ev = threading.Event()
        self.task = None
        self.campaign = None
        self.progress = None
        self.message = None
        self.history = deque(maxlen=12)

    @property
    def running(self):
        return self.task is not None and not self.task.done()

    def status(self) -> dict:
        p = self.progress
        return {"state": ("stopping" if self.stop_ev.is_set() else "running") if self.running else "idle",
                "campaign": self.campaign, "message": self.message,
                "progress": None if p is None else {k: p.get(k) for k in ("index", "total", "key", "count", "sent", "counts",
                                                                            "last_rtt_ms")},
                "history": list(self.history)}

    def _on_progress(self, state):          # worker thread: replace the dict (no shared mutation)
        self.progress = dict(state)

    def _on_run_done(self, spec, st):       # worker thread
        self.history.appendleft({"key": spec.key, "ok": st["n_ok"], "n": st["n_requests"],
                                 "missing": st["n_missing"], "corrupted": st["n_corrupted"],
                                 "duplicate": st["n_duplicate"], "late": st["n_out_of_order_or_late"],
                                 "rtt_median_ms": st["rtt_median_ms"], "rtt_p95_ms": st["rtt_p95_ms"],
                                 "achieved_rate_msg_s": st["achieved_rate_msg_s"],
                                 "recovery_mean_s": st["recovery_mean_s"]})

    def start(self, name, plan):
        """Raises ValueError if the campaign cannot be used (e.g. same name, other plan)."""
        if self.running:
            raise RuntimeError("a benchmark is already running")
        camp = Campaign(self.env, name, plan)
        self.stop_ev.clear()
        self.campaign, self.progress, self.message = name, None, "starting"
        self.task = asyncio.create_task(self._run(camp))

    def start_single(self, protocol, payload_len, rate, count, fault):
        name = "single_" + datetime.now().strftime("%Y%m%d_%H%M%S")
        plan = make_plan(protocols=[protocol], sizes=[payload_len], rates=[rate], reps=1, count=count,
                         faults=[fault], fault_first=min(25, max(1, count // 4)), fault_every=max(1, min(50, count // 4)))
        self.start(name, plan)
        return name

    async def _run(self, camp):
        try:
            done, failed, skipped = await asyncio.to_thread(
                run_campaign, self.env, camp, self.stop_ev, self._on_progress, self._on_run_done)
            todo = len(camp.pending())
            self.message = (f"{'stopped' if self.stop_ev.is_set() else 'finished'}: {done} runs saved, "
                            f"{failed} failed, {skipped} were already done, {todo} still to do")
        except Exception as e:  # never let a bug kill the server
            self.message = f"error: {type(e).__name__}: {e}"
            self.log.say(f"BENCH campaign error: {type(e).__name__}: {e}")
        finally:
            self.stop_ev.clear()
            self.log.say(f"BENCH {self.message}")

    def stop(self):
        self.stop_ev.set()
