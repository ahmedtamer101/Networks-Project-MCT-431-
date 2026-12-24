"""Gateway core: states, bounded queue, ids, acks/retries, duplicate + stale protection.
It never computes a verdict. Only station B does (Req. III); the gateway counts what B reports."""
import asyncio
import time

from .config import Config

IDLE, RUNNING, PAUSED, FAULT = "Idle", "Running", "Paused", "Fault"


class Rejected(Exception):
    pass


class NoAck(Exception):
    pass


class NoCompletion(Exception):
    pass


class LinkDown(Exception):
    pass


def _is_u32(v):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 0xFFFFFFFF


class Peer:
    """One device (A or B) as seen from the gateway: its link, heartbeat and pending requests."""

    def __init__(self, name, gw):
        self.name, self.gw = name, gw
        self.link = None
        self.ack_w = {}     # (kind, id) -> future for the ack (acceptance)
        self.done_w = {}    # (kind, id) -> future for done/result (completion)
        self.sent_at = {}   # (kind, id) -> perf_counter of first send, for the stale-result check
        self.max_age = {}   # (kind, id) -> maximum accepted result age
        self.last_hb = None
        self.hb_up_ms = None
        self.hb_state = None
        self.hb_msg = None   # the last heartbeat as received (has "fw", and "rssi" for B)
        self.was_healthy = False

    def healthy(self) -> bool:
        return (self.link is not None and self.link.up and self.last_hb is not None and
                time.perf_counter() - self.last_hb <= self.gw.cfg.hb_timeout_s)

    def hb_age_ms(self):
        return None if self.last_hb is None else int((time.perf_counter() - self.last_hb) * 1000)

    def link_down(self):
        self.last_hb = None
        self.fail_waiters(LinkDown(f"{self.name} link down"))

    def fail_waiters(self, exc):
        for d in (self.ack_w, self.done_w):
            for fut in list(d.values()):
                if not fut.done():
                    fut.set_exception(exc)

    # ---- incoming messages ----
    def on_msg(self, msg: dict):
        t = msg.get("type")
        log = self.gw.log
        if msg.get("v") != 1:
            log.say(f"{self.name}: dropped message with bad version: {str(msg)[:80]}")
            return
        if t == "hb":
            up = msg.get("up_ms")
            if _is_u32(up) and self.hb_up_ms is not None and up < self.hb_up_ms:
                self.gw.device_rebooted(self)
            self.last_hb = time.perf_counter()
            self.hb_up_ms = up if _is_u32(up) else self.hb_up_ms
            self.hb_state = msg.get("state")
            self.hb_msg = msg
            self.gw.on_heartbeat(self, msg)
        elif t == "ack":
            key = self._key(msg, ("job_id", "job"), ("cmd_id", "cmd"))
            self._deliver(self.ack_w, key, msg, "ack")
        elif t == "done":
            self._deliver(self.done_w, self._key(msg, ("cmd_id", "cmd")), msg, "done")
        elif t == "result":
            key = self._key(msg, ("job_id", "job"))
            if key is not None and key in self.sent_at:
                age = time.perf_counter() - self.sent_at[key]
                if age > self.max_age.get(key, self.gw.cfg.max_result_age_s):
                    log.write(self.name, "evt", event="stale_result_dropped", id=key[1], age_s=round(age, 3))
                    log.say(f"{self.name}: STALE result for job {key[1]} (age {age:.1f}s) dropped")
                    return
            self._deliver(self.done_w, key, msg, "result")
        elif t == "part" and self.name == "A":
            self.gw.on_part(msg)
        else:
            log.say(f"{self.name}: dropped unknown message {str(msg)[:80]}")

    @staticmethod
    def _key(msg, *fields):
        for field, kind in fields:
            if field in msg:
                return (kind, msg[field]) if _is_u32(msg[field]) else None
        return None

    def _deliver(self, table, key, msg, what):
        fut = table.get(key) if key is not None else None
        if fut is None or fut.done():
            # Nobody is waiting for this id: late, repeated or unknown. Never treat it as new data.
            self.gw.log.write(self.name, "evt", event=f"stale_or_duplicate_{what}", msg=msg)
            self.gw.log.say(f"{self.name}: ignored {what} for {key} (not outstanding)")
            return
        fut.set_result(msg)

    # ---- sending with ack, retries and completion ----
    async def transact(self, msg, kind, id_, completion_timeout=None):
        """Send msg (same id every try). Returns (ack, completion_or_None).
        Logs delivery / acceptance / completion as three separate events."""
        cfg, gw = self.gw.cfg, self.gw
        loop = asyncio.get_running_loop()
        key = (kind, id_)
        ack_f = loop.create_future()
        self.ack_w[key] = ack_f
        done_f = None
        if completion_timeout is not None:
            done_f = loop.create_future()
            self.done_w[key] = done_f
            self.max_age[key] = max(cfg.max_result_age_s, completion_timeout)
        self.sent_at[key] = time.perf_counter()
        try:
            for attempt in range(1 + cfg.max_retries):
                try:
                    await self.link.send(msg)
                except ConnectionError as e:
                    raise LinkDown(str(e))
                gw.event("delivery", self.name, kind, id_, attempt=attempt + 1)
                try:
                    ack = await asyncio.wait_for(asyncio.shield(ack_f), cfg.ack_timeout_s)
                    break
                except asyncio.TimeoutError:
                    gw.event("ack_timeout", self.name, kind, id_, attempt=attempt + 1)
            else:
                raise NoAck(f"{self.name}: no ack for {kind} {id_} after {1 + cfg.max_retries} sends")
            if ack.get("status") != "accepted":
                gw.event("rejected", self.name, kind, id_, reason=ack.get("reason"))
                raise Rejected(ack.get("reason", "?"))
            gw.event("acceptance", self.name, kind, id_, dup=bool(ack.get("dup")))
            if done_f is None:
                return ack, None
            try:
                res = await asyncio.wait_for(asyncio.shield(done_f), completion_timeout)
            except asyncio.TimeoutError:
                raise NoCompletion(f"{self.name}: {kind} {id_} not completed in {completion_timeout:.1f}s")
            gw.event("completion", self.name, kind, id_)
            return ack, res
        finally:
            for d in (self.ack_w, self.done_w, self.sent_at, self.max_age):
                d.pop(key, None)
            for f in (ack_f, done_f):  # a link loss may have put an error on a future nobody awaited
                if f is not None and f.done() and not f.cancelled():
                    f.exception()     # (marks it as read; avoids "Future exception was never retrieved")

    def send_nowait(self, msg):
        """Fire-and-forget (used for the ack the gateway gives to A's parts)."""
        async def _go():
            try:
                await self.link.send(msg)
            except ConnectionError:
                pass
        self.gw.spawn(_go())


class Gateway:
    def __init__(self, cfg: Config, log, ids):
        self.cfg, self.log, self.ids = cfg, log, ids
        self.a = Peer("A", self)
        self.b = Peer("B", self)
        self.state = IDLE
        self.queue = asyncio.Queue(maxsize=cfg.queue_capacity)
        self.tasks = set()
        self.reset_batch(0, 0)
        self.rule = None
        self.inspect_ms = 0
        self.fault_reason = None
        self.batch_done = asyncio.Event()
        self.in_flight = None
        self.results = []
        # +1 on every start and stop. A job that was sent in an older batch can never be counted
        # (or cause a Fault) in a newer one: its answer is "stale" by definition.
        self.batch_no = 0

    # ---- helpers ----
    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    def event(self, name, dev, kind, id_, **extra):
        self.log.write("gw", "evt", event=name, dev=dev, kind=kind, id=id_, **extra)

    def reset_batch(self, target, base):
        self.target, self.job_base = target, base
        self.produced = self.inspected = self.accepted = self.rejected = 0
        self.queue_full_count = 0
        self.seen_parts = set()

    def status(self) -> dict:
        return {"state": self.state, "fault": self.fault_reason,
                "batch": {"target": self.target, "produced": self.produced, "inspected": self.inspected,
                          "accepted": self.accepted, "rejected": self.rejected},
                "queue": {"depth": self.queue.qsize(), "capacity": self.cfg.queue_capacity},
                "a": {"conn": self.a.healthy(), "hb_age_ms": self.a.hb_age_ms()},
                "b": {"conn": self.b.healthy(), "hb_age_ms": self.b.hb_age_ms()}}

    def set_state(self, new):
        if new != self.state:
            self.log.say(f"STATE {self.state} -> {new}")
            self.log.write("gw", "evt", event="state", old=self.state, new=new)
            self.state = new

    # ---- safe state ----
    def fault(self, reason: str):
        if self.state == FAULT:
            return
        self.fault_reason = reason
        self.log.say(f"FAULT: {reason}")
        # Jobs that are not finished stay 'unfinished': never counted as accepted/rejected.
        unfinished = ([self.in_flight] if self.in_flight is not None else []) + [j for j, _ in list(self.queue._queue)]
        self.log.write("gw", "evt", event="fault", reason=reason, unfinished_job_ids=unfinished)
        self.set_state(FAULT)
        self.batch_done.set()
        self.spawn(self._stop_a())

    async def _stop_a(self):
        """Best effort: tell A to stop making parts."""
        if not self.a.healthy():
            return
        try:
            cid = self.ids.cmd_id()
            await self.a.transact({"v": 1, "type": "stop", "cmd_id": cid}, "cmd", cid, completion_timeout=3.0)
        except Exception as e:
            self.log.say(f"could not stop A ({e}); A's own retry limit will stop it")

    def active(self):
        return self.state in (RUNNING, PAUSED)

    def device_rebooted(self, peer):
        self.log.say(f"{peer.name} rebooted (uptime went backwards)")
        if self.active():
            self.fault(f"{peer.name} rebooted during the batch")

    def on_heartbeat(self, peer, msg):
        if peer.name == "A" and self.active() and msg.get("state") == "Fault":
            self.fault("station A reports Fault")

    async def monitor(self):
        """Connectivity: a device with no heartbeat for hb_timeout_s is disconnected -> safe state."""
        while True:
            await asyncio.sleep(0.25)
            for p in (self.a, self.b):
                h = p.healthy()
                if p.was_healthy and not h:
                    self.log.say(f"{p.name} DISCONNECTED (no heartbeat for {self.cfg.hb_timeout_s:.0f}s or link lost)")
                    self.log.write("gw", "evt", event="disconnected", dev=p.name)
                    p.fail_waiters(LinkDown(f"{p.name} heartbeat lost"))
                    if p is self.b and self.b.link.up:
                        self.b.link.drop("no heartbeat")  # force a clean reconnect
                    if self.active():
                        self.fault(f"station {p.name} disconnected")
                if h and not p.was_healthy:
                    self.log.say(f"{p.name} connected (heartbeat OK)")
                    self.log.write("gw", "evt", event="connected", dev=p.name)
                p.was_healthy = h

    # ---- parts from A ----
    def on_part(self, msg: dict):
        jid, pid = msg.get("job_id"), msg.get("part_id")

        def reply(status, reason=None, dup=False):
            m = {"v": 1, "type": "ack", "job_id": jid, "status": status}
            if reason:
                m["reason"] = reason
            if dup:
                m["dup"] = True
            self.a.send_nowait(m)

        if not (_is_u32(jid) and _is_u32(pid)):
            self.log.say(f"bad part from A: {str(msg)[:80]}")
            return  # cannot even name the id; A will time out and retry/Fault
        if jid in self.seen_parts:  # same id twice: do not enqueue again
            self.log.say(f"duplicate part job_id={jid} (acked again, not queued again)")
            return reply("accepted", dup=True)
        if not self.active():
            return reply("rejected", "bad_state")
        if not (self.job_base < jid <= self.job_base + self.target and pid == jid - self.job_base):
            self.log.say(f"part job_id={jid} part_id={pid} is not in the current batch: rejected")
            return reply("rejected", "out_of_range")
        try:
            self.queue.put_nowait((jid, pid))
        except asyncio.QueueFull:
            self.queue_full_count += 1  # POLICY: block production. A holds the part and asks again.
            self.log.write("gw", "evt", event="queue_full", job_id=jid)
            return reply("rejected", "queue_full")
        self.seen_parts.add(jid)
        self.produced += 1
        reply("accepted")

    # ---- dispatch to B ----
    async def dispatcher(self):
        while True:
            # Only Running sends new jobs. Paused = the whole line holds: A makes no parts and B gets
            # no new jobs (the one job already at B finishes and is counted). The queue keeps its parts.
            if self.state != RUNNING or self.queue.empty():
                await asyncio.sleep(0.005)
                continue
            jid, pid = self.queue.get_nowait()
            batch = self.batch_no
            self.in_flight = jid
            msg = {"v": 1, "type": "job", "job_id": jid, "part_id": pid}
            try:
                _, res = await self.b.transact(msg, "job", jid, completion_timeout=self.inspect_ms / 1000 + self.cfg.completion_slack_s)
            except (Rejected, NoAck, NoCompletion, LinkDown) as e:
                if batch == self.batch_no and self.active():
                    self.fault(f"job {jid} (part {pid}) not completed: {e}")  # stays 'unfinished', never counted
                else:
                    self.log.say(f"job {jid}: {e} (its batch was already stopped/faulted: ignored)")
                continue
            finally:
                self.in_flight = None
            if batch != self.batch_no:
                self.log.write("gw", "evt", event="old_batch_result_dropped", job_id=jid, msg=res)
                self.log.say(f"result for job {jid} belongs to a stopped batch: NOT counted")
                continue
            self.on_result(jid, pid, res)

    def on_result(self, jid, pid, res):
        if not self.active():  # Fault (or Idle): the batch already failed or ended; do not count anything
            self.log.write("gw", "evt", event="result_not_counted", state=self.state, job_id=jid, msg=res)
            self.log.say(f"result for job {jid} arrived in state {self.state}: NOT counted")
            return
        verdict = res.get("verdict")
        if res.get("part_id") != pid or verdict not in ("PASS", "FAIL"):
            return self.fault(f"bad result for job {jid}: {str(res)[:100]}")
        if (res.get("N"), res.get("K")) != self.rule:
            return self.fault(f"result for job {jid} used rule N={res.get('N')} K={res.get('K')}, expected {self.rule}")
        self.inspected += 1
        if verdict == "PASS":
            self.accepted += 1
        else:
            self.rejected += 1
        self.results.append((jid, pid, verdict))
        self.log.say(f"part {pid} (job {jid}): {verdict}   [{self.inspected}/{self.target}]")
        if self.inspected == self.target:
            self.log.say(f"BATCH COMPLETE: target={self.target} inspected={self.inspected} "
                         f"accepted={self.accepted} rejected={self.rejected}")
            self.log.write("gw", "evt", event="batch_complete", **self.status()["batch"])
            self.set_state(IDLE)
            self.batch_done.set()

    # ---- operator actions ----
    async def wait_healthy(self, timeout=20.0):
        end = time.perf_counter() + timeout
        while not (self.a.healthy() and self.b.healthy()):
            if time.perf_counter() > end:
                raise TimeoutError(f"devices not ready: A={self.a.healthy()} B={self.b.healthy()}")
            await asyncio.sleep(0.1)

    async def _cmd(self, peer, type_, **fields):
        cid = self.ids.cmd_id()
        msg = {"v": 1, "type": type_, "cmd_id": cid, **fields}
        return await peer.transact(msg, "cmd", cid, completion_timeout=5.0)

    async def start_batch(self, target, cycle_ms, inspect_ms, N, K):
        if self.state != IDLE:
            raise Rejected(f"bad_state ({self.state})")
        await self.wait_healthy()
        if self.a.hb_state not in (None, IDLE):  # e.g. A still in Fault from an earlier problem
            self.log.say(f"A reports {self.a.hb_state}: sending stop first")
            await self._stop_a()
        self.fault_reason = None
        self.batch_done.clear()
        self.results = []
        while not self.queue.empty():
            self.queue.get_nowait()
        self.batch_no += 1
        base = self.ids.job_base(target)
        self.reset_batch(target, base)
        self.rule, self.inspect_ms = (N, K), inspect_ms
        # N and K travel to B at run time as a validated command with id + ack + done.
        await self._cmd(self.b, "set_rule", N=N, K=K)
        await self._cmd(self.b, "set_inspect_ms", ms=inspect_ms)
        await self._cmd(self.a, "set_cycle_ms", ms=cycle_ms)
        self.set_state(RUNNING)
        self.log.say(f"BATCH START target={target} cycle={cycle_ms}ms inspect={inspect_ms}ms N={N} K={K} "
                     f"job_ids {base + 1}..{base + target}")
        try:
            await self._cmd(self.a, "start", target=target, job_base=base)
        except (Rejected, NoAck, NoCompletion, LinkDown) as e:
            self.fault(f"station A did not start the batch: {e}")  # never sit in Running with nothing running
            raise

    async def _a_cmd_tolerant(self, type_):
        """pause/resume for A. 'bad_state' from A is fine when A has already made every part
        (A is Idle then); any other failure is a Fault."""
        if self.produced >= self.target:
            self.log.say(f"A has made all {self.target} parts: {type_} applies to the gateway only")
            return
        try:
            await self._cmd(self.a, type_)
        except Rejected as e:
            if "bad_state" not in str(e):
                self.fault(f"station A rejected {type_}: {e}")
                raise
            self.log.say(f"A answered bad_state to {type_} (it is not producing): gateway only")
        except (NoAck, NoCompletion, LinkDown) as e:
            self.fault(f"station A did not confirm {type_}: {e}")
            raise

    async def pause(self):
        if self.state != RUNNING:
            raise Rejected(f"bad_state ({self.state})")
        self.set_state(PAUSED)  # first: no new job goes to B from now on
        await self._a_cmd_tolerant("pause")

    async def resume(self):
        if self.state != PAUSED:
            raise Rejected(f"bad_state ({self.state})")
        await self._a_cmd_tolerant("resume")
        if self.state == PAUSED:  # (not if A failed and we went to Fault)
            self.set_state(RUNNING)

    async def stop(self) -> str:
        """Operator stop. Also the ONLY way out of Fault (the operator acknowledges the fault).
        Always ends in Idle, even if A cannot be reached; returns a note on what A said."""
        if self.state == IDLE:
            raise Rejected("bad_state (Idle)")
        old, reason = self.state, self.fault_reason
        self.batch_no += 1  # anything still out there now belongs to an old batch: never counted
        while not self.queue.empty():
            self.queue.get_nowait()
        self.fault_reason = None
        self.set_state(IDLE)
        self.batch_done.set()
        if not self.a.healthy():
            note = "A not connected (a rebooted A starts in Idle)"
        else:
            try:
                await self._cmd(self.a, "stop")
                note = "A confirmed stop"
            except Rejected as e:
                note = f"A was already stopped ({e})"
            except (NoAck, NoCompletion, LinkDown) as e:
                note = f"A did not confirm stop ({e}); A stops by itself when its parts are refused"
        self.log.write("gw", "evt", event="operator_stop", old_state=old, fault_reason=reason, note=note)
        self.log.say(f"STOP from {old}: {note}")
        return note
