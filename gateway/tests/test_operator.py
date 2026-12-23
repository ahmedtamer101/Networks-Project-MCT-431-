"""Operator interface without hardware: command validation, token check, duplicate cmd_id,
log redaction, and the HTTP/WebSocket API."""
import json
import unittest

from aiohttp.test_utils import TestClient, TestServer

from s7gw.config import Config
from s7gw.core import Gateway, IDLE, RUNNING
from s7gw.eventlog import EventLog
from s7gw.opcmd import Operator, validate_fields, redact
from s7gw.web import make_app

TOKEN = "s3cret-token-VALUE"


class StubGw:
    """Just enough of the gateway: records calls instead of talking to devices."""
    def __init__(self):
        self.state, self.calls, self.batch_no = IDLE, [], 0
        self.results, self.fault_reason = [], None

    def status(self):
        return {"state": self.state, "fault": None,
                "batch": {"target": 0, "produced": 0, "inspected": 0, "accepted": 0, "rejected": 0},
                "queue": {"depth": 0, "capacity": 16},
                "a": {"conn": True, "hb_age_ms": 5}, "b": {"conn": True, "hb_age_ms": 5}}

    async def start_batch(self, *a):
        self.calls.append(("start", a))
        self.state = RUNNING


class Cmds:
    def __init__(self):
        self.rows = []

    def write(self, link, direction, **f):
        self.rows.append(f)


def good_start(**over):
    m = {"v": 1, "cmd_id": 1, "token": TOKEN, "action": "start", "target": 20, "cycle_ms": 500,
         "inspect_ms": 300, "N": 7, "K": 3}
    m.update(over)
    return m


class ValidateTests(unittest.TestCase):
    def test_good_start(self):
        f, r, _ = validate_fields("start", good_start())
        self.assertIsNone(r)
        self.assertEqual(f, {"target": 20, "cycle_ms": 500, "inspect_ms": 300, "N": 7, "K": 3})

    def test_bad_values(self):
        cases = [
            ({"N": 0}, "out_of_range"), ({"N": 65536}, "out_of_range"), ({"K": -1}, "out_of_range"),
            ({"target": 0}, "out_of_range"), ({"cycle_ms": 9}, "out_of_range"),
            ({"inspect_ms": 60001}, "out_of_range"),
            ({"N": "7"}, "bad_field"), ({"N": 7.0}, "bad_field"), ({"N": True}, "bad_field"),
            ({"K": None}, "bad_field"),
        ]
        for over, want in cases:
            _, r, _ = validate_fields("start", good_start(**over))
            self.assertEqual(r, want, over)

    def test_missing_field_and_unknown_action(self):
        m = good_start()
        del m["N"]
        self.assertEqual(validate_fields("start", m)[1], "bad_field")
        self.assertEqual(validate_fields("explode", {})[1], "bad_type")
        self.assertEqual(validate_fields("start", [1, 2])[1], "bad_json")

    def test_set_mode(self):
        self.assertIsNone(validate_fields("set_mode", {"mode": "benchmark"})[1])
        self.assertEqual(validate_fields("set_mode", {"mode": "turbo"})[1], "out_of_range")
        self.assertEqual(validate_fields("set_mode", {"mode": 3})[1], "bad_field")

    def test_redact_hides_token(self):
        raw = json.dumps(good_start())
        out = redact(raw, TOKEN)
        self.assertNotIn(TOKEN, out)
        self.assertIn('"token":"***"', out.replace(" ", ""))
        # broken JSON still must not leak it
        self.assertNotIn(TOKEN, redact('{"token": "' + TOKEN + '", "action": "sta', TOKEN))
        self.assertNotIn(TOKEN, redact('{"token": "' + TOKEN, TOKEN))
        self.assertLessEqual(len(redact("x" * 1000)), 200)


class MqttCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.gw, self.cmds = StubGw(), Cmds()
        self.op = Operator(self.gw, EventLog(None, echo=False), self.cmds, token=TOKEN)

    async def send(self, msg):
        raw = msg if isinstance(msg, bytes) else json.dumps(msg).encode()
        return await self.op.handle_mqtt(raw)

    async def test_good_command_runs(self):
        ack = await self.send(good_start(cmd_id=10))
        self.assertEqual((ack["status"], ack["cmd_id"]), ("accepted", 10))
        self.assertEqual(self.gw.calls, [("start", (20, 500, 300, 7, 3))])

    async def test_wrong_or_missing_token_is_unauthorized_and_not_run(self):
        for tok in ("wrong", "", None, 123):
            m = good_start(cmd_id=11, token=tok)
            ack = await self.send(m)
            self.assertEqual(ack["reason"], "unauthorized", tok)
        m = good_start(cmd_id=12)
        del m["token"]
        self.assertEqual((await self.send(m))["reason"], "unauthorized")
        self.assertEqual(self.gw.calls, [])
        self.assertEqual(sum(1 for r in self.cmds.rows if r["reason"] == "unauthorized"), 5)

    async def test_no_token_configured_rejects_everything(self):
        self.op.token = None
        self.assertEqual((await self.send(good_start()))["reason"], "unauthorized")

    async def test_malformed_is_rejected_and_logged_without_token(self):
        for raw, reason in [(b"not json at all", "bad_json"), (b"\xff\xfe", "bad_json"), (b"[1,2]", "bad_json"),
                            (b"x" * 5000, "bad_json")]:
            self.assertEqual((await self.send(raw))["reason"], reason)
        for i, (over, reason) in enumerate([({"N": 0}, "out_of_range"), ({"K": "a"}, "bad_field"),
                                            ({"v": 2}, "bad_field"), ({"action": "explode"}, "bad_type"),
                                            ({"cmd_id": "x"}, "bad_field")]):
            over = dict({"cmd_id": 100 + i}, **over)       # every command needs its own id
            self.assertEqual((await self.send(good_start(**over)))["reason"], reason, over)
        self.assertEqual(self.gw.calls, [])
        self.assertTrue(all(r["status"] == "rejected" for r in self.cmds.rows))
        # a rejected command's id is remembered too: sending it again gives the same answer
        again = await self.send(good_start(cmd_id=100, N=7))
        self.assertTrue(again.get("dup"))
        self.assertEqual(again["reason"], "out_of_range")
        self.assertNotIn(TOKEN, json.dumps(self.cmds.rows))

    async def test_duplicate_cmd_id_runs_once(self):
        a1 = await self.send(good_start(cmd_id=20))
        a2 = await self.send(good_start(cmd_id=20))
        self.assertEqual(len(self.gw.calls), 1)
        self.assertTrue(a2.get("dup"))
        self.assertEqual(a2["status"], a1["status"])
        self.assertEqual(a2["cmd_id"], 20)

    async def test_unauthorized_does_not_burn_the_id(self):
        await self.send(good_start(cmd_id=30, token="wrong"))
        ack = await self.send(good_start(cmd_id=30))
        self.assertEqual(ack["status"], "accepted")

    async def test_state_and_mode_rules(self):
        ack = await self.send({"v": 1, "cmd_id": 40, "token": TOKEN, "action": "set_mode", "mode": "benchmark"})
        self.assertEqual(ack["status"], "accepted")
        ack = await self.send(good_start(cmd_id=41))           # benchmark is a placeholder
        self.assertEqual((ack["status"], ack["reason"]), ("rejected", "bad_state"))
        self.assertEqual(self.gw.calls, [])
        self.gw.state = RUNNING
        ack = await self.send({"v": 1, "cmd_id": 42, "token": TOKEN, "action": "set_mode", "mode": "production"})
        self.assertEqual(ack["reason"], "bad_state")           # mode only changes while Idle


class HttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gw, self.cmds = StubGw(), Cmds()
        self.op = Operator(self.gw, EventLog(None, echo=False), self.cmds, token=TOKEN)
        self.client = TestClient(TestServer(make_app(self.op)))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_page_and_status(self):
        r = await self.client.get("/")
        self.assertEqual(r.status, 200)
        self.assertIn("Operator", await r.text())
        j = await (await self.client.get("/api/status")).json()
        self.assertEqual((j["state"], j["mode"]), ("Idle", "production"))

    async def test_start_ok_then_bad_cases_are_logged(self):
        body = {"target": 5, "cycle_ms": 100, "inspect_ms": 50, "N": 7, "K": 3}
        r = await self.client.post("/api/start", json=body)
        self.assertEqual((r.status, (await r.json())["status"]), (200, "accepted"))
        self.assertEqual(self.gw.calls[0][1], (5, 100, 50, 7, 3))
        r = await self.client.post("/api/start", json=dict(body, N=0))
        self.assertEqual((r.status, (await r.json())["reason"]), (400, "out_of_range"))
        r = await self.client.post("/api/start", data="{oops", headers={"Content-Type": "application/json"})
        self.assertEqual((r.status, (await r.json())["reason"]), (400, "bad_json"))
        r = await self.client.post("/api/start", data="x=1", headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(r.status, 415)
        r = await self.client.post("/api/nothing", json={})
        self.assertEqual(r.status, 400)
        self.assertEqual(len(self.gw.calls), 1)                 # only the good one ran
        self.assertEqual([x["status"] for x in self.cmds.rows], ["accepted"] + ["rejected"] * 4)

    async def test_websocket_sends_status_first(self):
        async with self.client.ws_connect("/ws") as ws:
            m = await ws.receive_json(timeout=2)
            self.assertEqual((m["type"], m["state"]), ("status", "Idle"))


class EventTests(unittest.TestCase):
    def test_results_announced_once(self):
        gw = StubGw()
        op = Operator(gw, EventLog(None, echo=False), Cmds(), token=TOKEN)
        self.assertEqual(op.new_events(), [])
        gw.results.append((101, 1, "PASS"))
        gw.results.append((102, 2, "FAIL"))
        ev = op.new_events()
        self.assertEqual([(e["part_id"], e["verdict"]) for e in ev], [(1, "PASS"), (2, "FAIL")])
        self.assertEqual(op.new_events(), [])
        gw.state, gw.fault_reason = "Fault", "x"
        self.assertEqual(op.new_events()[0]["type"], "fault")
        self.assertEqual(op.new_events(), [])
        gw.results = []                                         # new batch replaces the list
        gw.results.append((201, 1, "PASS"))
        self.assertEqual(len(op.new_events()), 1)


if __name__ == "__main__":
    unittest.main()
