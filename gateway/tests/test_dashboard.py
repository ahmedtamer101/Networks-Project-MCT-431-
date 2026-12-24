"""Operator dashboard (static/index.html) without hardware:
- it loads nothing from the internet (the hotspot has no internet),
- every element id the script uses exists in the page,
- every command the page sends is a command the gateway knows,
- the fake-data demo server (bench/dashboard_demo.py) serves the page, refuses bad commands like
  the real gateway, runs a short fake batch to the end, and marks its status as demo."""
import asyncio
import importlib.util
import os
import re
import unittest

from aiohttp.test_utils import TestClient, TestServer

from s7gw.opcmd import SPEC

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PAGE = os.path.join(ROOT, "gateway", "s7gw", "static", "index.html")
DEMO = os.path.join(ROOT, "bench", "dashboard_demo.py")


def page():
    with open(PAGE, encoding="utf-8") as f:
        return f.read()


class PageTest(unittest.TestCase):
    def test_nothing_from_the_internet(self):
        html = page()
        self.assertIsNone(re.search(r"""(src|href)\s*=\s*["']?\s*(https?:)?//""", html, re.I))
        self.assertIsNone(re.search(r"""@import|url\(\s*["']?\s*(https?:)?//""", html, re.I))
        self.assertNotIn("<link", html.lower())
        self.assertEqual(re.findall(r"<script\s+src", html, re.I), [])

    def test_every_id_used_by_the_script_exists(self):
        html = page()
        ids = set(re.findall(r'\sid="([^"]+)"', html))
        used = set(re.findall(r'\$\("([^"]+)"\)', html))
        self.assertTrue(used, "no $(...) calls found")
        missing = sorted(used - ids)
        self.assertEqual(missing, [], f"ids used in the script but not in the page: {missing}")
        self.assertEqual(len(re.findall(r'\sid="', html)), len(ids), "an id is used twice")

    def test_commands_are_known_to_the_gateway(self):
        sent = set(re.findall(r'send\("([a-z_]+)"', page()))
        self.assertEqual(sent, set(SPEC), "page and opcmd.SPEC disagree on the commands")

    def test_old_controls_still_there(self):
        html = page()
        for i in ("target", "cycle_ms", "inspect_ms", "N", "K", "b-start", "b-pause", "b-resume", "b-stop",
                  "bp-protocol", "bp-size", "bp-rate", "bp-count", "bp-fault", "bm-preset", "bm-campaign",
                  "bb-run", "bb-matrix", "bb-stop", "msg", "state", "fault", "events", "bl-hist"):
            self.assertIn(f'id="{i}"', html)
        self.assertEqual(len(re.findall(r'name="mode"', html)), 2)


def load_demo():
    spec = importlib.util.spec_from_file_location("dashboard_demo", DEMO)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class DemoServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import random
        from s7gw.eventlog import EventLog
        from s7gw.web import make_app
        d = load_demo()
        log = EventLog(None, echo=False)
        self.gw = d.FakeGateway(log, random.Random(1), 0.2)
        self.op = d.DemoOperator(self.gw, log, EventLog(None, echo=False), bench=d.FakeBench(random.Random(1), 50))
        self.hb = asyncio.create_task(self.gw.heartbeats())
        self.client = TestClient(TestServer(make_app(self.op)))
        await self.client.start_server()

    async def asyncTearDown(self):
        self.hb.cancel()
        await self.client.close()

    async def test_page_status_and_a_short_batch(self):
        r = await self.client.get("/")
        self.assertEqual(r.status, 200)
        self.assertIn("DEMO - FAKE DATA", await r.text())
        st = await (await self.client.get("/api/status")).json()
        self.assertTrue(st["demo"])
        r = await self.client.post("/api/start", json={"target": 5, "cycle_ms": 10, "inspect_ms": 0, "N": 3})
        self.assertEqual((r.status, (await r.json())["reason"]), (400, "bad_field"))       # K missing
        r = await self.client.post("/api/start", json={"target": 5, "cycle_ms": 10, "inspect_ms": 0, "N": 3, "K": 1})
        self.assertEqual((await r.json())["status"], "accepted")
        for _ in range(200):
            if self.gw.state == "Idle":
                break
            await asyncio.sleep(0.02)
        st = await (await self.client.get("/api/status")).json()
        self.assertEqual(st["state"], "Idle")
        b = st["batch"]
        self.assertEqual((b["produced"], b["inspected"], b["accepted"] + b["rejected"]), (5, 5, 5))
        events = self.op.new_events()
        self.assertEqual([e["part_id"] for e in events], [1, 2, 3, 4, 5])

    async def test_websocket_sends_status_first(self):
        ws = await self.client.ws_connect("/ws")
        msg = await ws.receive_json(timeout=2)
        self.assertEqual((msg["type"], msg["demo"]), ("status", True))
        await ws.close()


if __name__ == "__main__":
    unittest.main()
