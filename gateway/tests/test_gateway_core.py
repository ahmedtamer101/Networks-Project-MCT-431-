"""Gateway rules that need no hardware: full-queue policy, duplicate parts, bad parts, and that
a stale/unknown result is never counted."""
import asyncio
import unittest

from s7gw.config import Config
from s7gw.core import Gateway, RUNNING, IDLE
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


if __name__ == "__main__":
    unittest.main()
