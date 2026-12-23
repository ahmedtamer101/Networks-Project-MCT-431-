"""Gateway rules that need no hardware: full-queue policy, duplicate parts, bad parts, that
a stale/unknown result is never counted, pause, stop and Fault (safe state) behaviour."""
import asyncio
import time
import unittest

from s7gw.config import Config
from s7gw.core import Gateway, RUNNING, IDLE, PAUSED, FAULT
from s7gw.eventlog import EventLog


class FakeIds:
    next_cmd = 1

    def cmd_id(self):
        self.next_cmd += 1
        return self.next_cmd - 1


class FakeLink:
    up = True

    def __init__(self):
        self.sent = []

    async def send(self, msg):
        self.sent.append(msg)


class CoreTests(unittest.IsolatedAsyncioTestCase):
    def make(self, cap=2):
        gw = Gateway(Config(queue_capacity=cap), EventLog(None, echo=False), FakeIds())
        gw.a.link, gw.b.link = FakeLink(), FakeLink()
        gw.reset_batch(10, 100)
        gw.state = RUNNING
        return gw

    async def replies(self, gw):
        await asyncio.sleep(0.01)
        return gw.a.link.sent

    async def test_accept_then_duplicate_is_not_queued_twice(self):
        gw = self.make()
        gw.on_part({"job_id": 101, "part_id": 1})
        gw.on_part({"job_id": 101, "part_id": 1})
        r = await self.replies(gw)
        self.assertEqual(gw.queue.qsize(), 1)
        self.assertEqual(gw.produced, 1)
        self.assertEqual(r[0]["status"], "accepted")
        self.assertTrue(r[1].get("dup"))

    async def test_full_queue_blocks_production_and_can_retry_later(self):
        gw = self.make(cap=2)
        for i in (1, 2, 3):
            gw.on_part({"job_id": 100 + i, "part_id": i})
        r = await self.replies(gw)
        self.assertEqual([x["status"] for x in r], ["accepted", "accepted", "rejected"])
        self.assertEqual(r[2]["reason"], "queue_full")
        self.assertEqual(gw.produced, 2)          # the blocked part is NOT counted as produced
        gw.queue.get_nowait()                     # inspection frees a slot
        gw.on_part({"job_id": 103, "part_id": 3})  # A retries the SAME id
        r = await self.replies(gw)
        self.assertEqual(r[3]["status"], "accepted")
        self.assertFalse(r[3].get("dup"))
        self.assertEqual(gw.produced, 3)

    async def test_part_outside_batch_rejected(self):
        gw = self.make()
        gw.on_part({"job_id": 50, "part_id": 50})      # old batch
        gw.on_part({"job_id": 103, "part_id": 7})      # part_id does not match job_id - job_base
        r = await self.replies(gw)
        self.assertTrue(all(x["reason"] == "out_of_range" for x in r))
        self.assertEqual(gw.queue.qsize(), 0)

    async def test_part_when_idle_rejected(self):
        gw = self.make()
        gw.state = IDLE
        gw.on_part({"job_id": 101, "part_id": 1})
        r = await self.replies(gw)
        self.assertEqual(r[0]["reason"], "bad_state")

    async def test_unknown_result_is_ignored(self):
        gw = self.make()
        gw.b.on_msg({"v": 1, "type": "result", "job_id": 101, "part_id": 1, "verdict": "PASS", "N": 7, "K": 3})
        self.assertEqual(gw.inspected, 0)


class AutoLink:
    """A fake device. For every command/job it is sent it answers ack (+ done/result) through the
    peer, like A or B would. result_delay=None means 'accepts jobs but never finishes them'."""
    up = True

    def __init__(self, peer, reject=None, result_delay=0.0):
        self.peer, self.reject, self.result_delay = peer, reject, result_delay
        self.sent = []

    async def send(self, msg):
        self.sent.append(msg)
        asyncio.get_running_loop().call_soon(self._answer, msg)

    def _answer(self, m):
        if m["type"] == "ack":
            return
        idk = "job_id" if m["type"] == "job" else "cmd_id"
        if self.reject:
            return self.peer.on_msg({"v": 1, "type": "ack", idk: m[idk], "status": "rejected", "reason": self.reject})
        self.peer.on_msg({"v": 1, "type": "ack", idk: m[idk], "status": "accepted"})
        if m["type"] != "job":
            return self.peer.on_msg({"v": 1, "type": "done", "cmd_id": m["cmd_id"], "result": "applied"})
        if self.result_delay is not None:
            res = {"v": 1, "type": "result", "job_id": m["job_id"], "part_id": m["part_id"], "verdict": "PASS", "N": 7, "K": 3}
            asyncio.get_running_loop().call_later(self.result_delay, self.peer.on_msg, res)


def mark_alive(peer):
    peer.last_hb = time.perf_counter() + 3600  # 'heartbeat just arrived' for the whole test


class SafeStateTests(unittest.IsolatedAsyncioTestCase):
    def make(self, a_reject=None, b_delay=0.0, slack=5.0):
        cfg = Config(queue_capacity=4, completion_slack_s=slack, ack_timeout_s=0.2)
        gw = Gateway(cfg, EventLog(None, echo=False), FakeIds())
        gw.a.link = AutoLink(gw.a, reject=a_reject)
        gw.b.link = AutoLink(gw.b, result_delay=b_delay)
        gw.reset_batch(10, 100)
        gw.rule, gw.inspect_ms = (7, 3), 0
        gw.state = RUNNING
        self.disp = asyncio.create_task(gw.dispatcher())
        self.addAsyncCleanup(self._cancel)
        return gw

    async def _cancel(self):
        self.disp.cancel()
        await asyncio.gather(self.disp, return_exceptions=True)

    async def test_pause_holds_queue_and_b_gets_no_job(self):
        gw = self.make()
        mark_alive(gw.a)
        await gw.pause()
        self.assertEqual(gw.state, PAUSED)
        self.assertEqual(gw.a.link.sent[-1]["type"], "pause")
        gw.on_part({"job_id": 101, "part_id": 1})   # a part A made just before the pause
        await asyncio.sleep(0.05)
        self.assertEqual(gw.queue.qsize(), 1)       # kept in the queue
        self.assertEqual(gw.b.link.sent, [])        # B got nothing while paused
        await gw.resume()
        await asyncio.sleep(0.05)
        self.assertEqual(gw.state, RUNNING)
        self.assertEqual([m["job_id"] for m in gw.b.link.sent], [101])
        self.assertEqual(gw.inspected, 1)

    async def test_pause_after_a_made_all_parts_does_not_ask_a(self):
        gw = self.make()
        gw.produced = gw.target  # A is done (and Idle); B may still be inspecting
        await gw.pause()
        await gw.resume()
        self.assertEqual(gw.a.link.sent, [])
        self.assertEqual(gw.state, RUNNING)

    async def test_result_during_fault_is_not_counted(self):
        gw = self.make(b_delay=0.1)
        gw.on_part({"job_id": 101, "part_id": 1})
        await asyncio.sleep(0.03)                   # job is at B now
        gw.fault("test: A unplugged")
        await asyncio.sleep(0.2)                    # B's result arrives during Fault
        self.assertEqual(gw.state, FAULT)
        self.assertEqual(gw.inspected, 0)

    async def test_stop_from_fault_when_a_is_unplugged(self):
        gw = self.make()
        gw.fault("test")
        note = await gw.stop()                      # A has no heartbeat: must not raise
        self.assertEqual(gw.state, IDLE)
        self.assertIn("not connected", note)

    async def test_stop_from_fault_when_a_rebooted_and_says_bad_state(self):
        gw = self.make(a_reject="bad_state")
        mark_alive(gw.a)
        gw.fault("test")
        await asyncio.sleep(0.05)                   # (the automatic stop to A is refused too)
        note = await gw.stop()
        self.assertEqual(gw.state, IDLE)
        self.assertIn("already stopped", note)

    async def test_job_at_b_during_stop_is_never_counted_and_causes_no_fault(self):
        gw = self.make(b_delay=0.2)
        gw.on_part({"job_id": 101, "part_id": 1})
        await asyncio.sleep(0.05)                   # accepted by B, result not yet back
        await gw.stop()
        await asyncio.sleep(0.3)
        self.assertEqual((gw.state, gw.inspected), (IDLE, 0))

    async def test_unfinished_job_after_stop_does_not_fault_idle_gateway(self):
        gw = self.make(b_delay=None, slack=0.2)     # B never finishes; deadline 0.2 s
        gw.on_part({"job_id": 101, "part_id": 1})
        await asyncio.sleep(0.05)
        await gw.stop()
        await asyncio.sleep(0.4)                    # the old job times out after the stop
        self.assertEqual(gw.state, IDLE)

    async def test_completion_timeout_while_running_is_fault(self):
        gw = self.make(b_delay=None, slack=0.2)
        gw.on_part({"job_id": 101, "part_id": 1})
        await asyncio.sleep(0.4)
        self.assertEqual(gw.state, FAULT)
        self.assertIn("not completed", gw.fault_reason)


if __name__ == "__main__":
    unittest.main()
