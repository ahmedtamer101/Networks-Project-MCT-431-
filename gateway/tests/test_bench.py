"""Benchmark harness tests without hardware: an in-memory echo device (same atr_respond as the
firmware) and a fake Modbus server that follows docs/messages.md section 10."""
import asyncio
import csv
import os
import tempfile
import threading
import time
import unittest
from collections import deque

from s7proto import atr_encode, atr_respond
from s7gw.bench import stats
from s7gw.bench.campaign import BenchEnv, Campaign, make_plan, run_campaign
from s7gw.bench.runner import Run, RunSpec, corrupt_after_crc
from s7gw.bench.timing import now
from s7gw.bench.transports import ModbusTransport, StreamTransport, bytes_to_regs, regs_to_bytes
from s7gw.eventlog import EventLog
from s7gw.links import JunkCounter
from s7proto import crc16_ccitt


class FakeStream(StreamTransport):
    """Answers every request like ESP32 A/B do, after `delay(seq)` seconds."""
    name = "fake"

    def __init__(self, delay=lambda seq: 0.0005, extra=None):
        self.delay, self.extra = delay, extra or {}
        self.q = deque()
        self.opens = 0
        self.up = False

    def open(self):
        self.opens += 1
        self.up = True

    def close(self):
        self.up = False

    def send(self, frame):
        if not self.up:
            raise ConnectionError("down")
        seq = int.from_bytes(frame[2:6], "big")
        self.q.append((now() + self.delay(seq), atr_respond(frame)))
        for f in self.extra.pop(seq, []):          # unsolicited frames injected by a test
            self.q.append((now(), f))
        self.q = deque(sorted(self.q, key=lambda x: x[0]))
        return now()

    def recv(self, timeout):
        end = now() + timeout
        while now() < end:
            if self.q and self.q[0][0] <= now():
                return (self.q.popleft()[1], now())
            time.sleep(0.0002)
        return None


def run(spec, tr=None, test_id=7):
    tr = tr or FakeStream()
    tr.open()
    return Run(spec, tr, test_id).execute()


class StatsTests(unittest.TestCase):
    def test_percentile_linear(self):
        self.assertEqual(stats.percentile([1, 2, 3, 4], 50), 2.5)
        self.assertAlmostEqual(stats.percentile(list(range(1, 101)), 95), 95.05)
        self.assertIsNone(stats.percentile([], 95))

    def test_summary_numbers(self):
        rows = [{"seq": i, "t_sched_s": i * 0.1, "t_send_s": i * 0.1, "t_recv_s": i * 0.1 + rtt / 1000,
                 "rtt_ms": rtt, "status": "ok", "fault": "none"} for i, rtt in enumerate([2.0, 4.0, 3.0, 5.0])]
        rows.append({"seq": 4, "t_sched_s": 0.4, "t_send_s": 0.4, "t_recv_s": None, "rtt_ms": None,
                     "status": "missing", "fault": "none"})
        rows.append({"seq": 1, "t_recv_s": 0.5, "status": "duplicate"})
        s = stats.summarize(rows, payload_len=64, deadline_s=1.0)
        self.assertEqual((s["n_requests"], s["n_ok"], s["n_missing"], s["n_duplicate"]), (5, 4, 1, 1))
        self.assertEqual(s["success_pct"], 80.0)
        self.assertEqual(s["rtt_mean_ms"], 3.5)
        self.assertEqual(s["rtt_median_ms"], 3.5)
        self.assertEqual(s["jitter_ms"], round((2 + 1 + 2) / 3, 3))         # |4-2|, |3-4|, |5-3|
        self.assertEqual(s["duration_s"], 1.4)                              # 0 .. 0.4 + 1.0 deadline
        self.assertEqual(s["goodput_B_s"], round(4 * 64 / 1.4, 1))          # duplicates not counted
        self.assertEqual(s["achieved_rate_msg_s"], 10.0)


class RunnerTests(unittest.TestCase):
    def spec(self, **kw):
        base = dict(protocol="tcp", payload_len=64, rate=200, count=20, fault_first=3, fault_every=5, deadline_ms=100)
        base.update(kw)
        return RunSpec(**base)

    def test_normal_run_all_ok(self):
        rows, s = run(self.spec())
        self.assertEqual((s["n_ok"], s["n_missing"], s["n_corrupted"], s["n_duplicate"]), (20, 0, 0, 0))
        self.assertEqual(s["injected"], 0)
        self.assertGreater(s["achieved_rate_msg_s"], 150)  # requested 200 msg/s
        self.assertLessEqual(s["achieved_rate_msg_s"], 201)

    def test_omit_counts_missing(self):
        rows, s = run(self.spec(fault="omit"))                 # seq 3, 8, 13, 18
        self.assertEqual((s["injected"], s["n_missing"], s["n_ok"]), (4, 4, 16))
        self.assertEqual([r["seq"] for r in rows if r["status"] == "missing"], [3, 8, 13, 18])

    def test_duplicate_detected_not_counted_twice(self):
        rows, s = run(self.spec(fault="duplicate"))
        self.assertEqual((s["injected"], s["n_duplicate"], s["n_ok"]), (4, 4, 20))
        self.assertAlmostEqual(s["goodput_B_s"] * s["duration_s"] / 64, 20, delta=0.2)  # 20 unique, not 24

    def test_corrupt_after_crc_is_nakked(self):
        f = atr_encode(1, 2, 16)
        self.assertNotEqual(corrupt_after_crc(f), f)
        rows, s = run(self.spec(fault="corrupt"))
        self.assertEqual((s["injected"], s["n_corrupted"], s["n_ok"]), (4, 4, 16))
        self.assertEqual({r["nak_status"] for r in rows if r["status"] == "corrupted"}, {"BAD_CRC"})

    def test_disconnect_measures_recovery(self):
        tr = FakeStream()
        rows, s = run(self.spec(fault="disconnect"), tr)
        self.assertEqual((s["n_disconnects"], s["n_recoveries"], s["n_ok"]), (4, 4, 20))
        self.assertEqual(tr.opens, 5)
        self.assertTrue(all(0 < r["recovery_s"] < 0.1 for r in rows if r["status"] == "recovered"))

    def test_late_answer_is_missing_then_late(self):
        tr = FakeStream(delay=lambda seq: 0.15 if seq == 4 else 0.0005)  # deadline is 0.1 s
        rows, s = run(self.spec(), tr)
        self.assertEqual((s["n_missing"], s["n_late"], s["n_ok"]), (1, 1, 19))
        self.assertIn("late answer", [r for r in rows if r["seq"] == 4 and r["status"] == "missing"][0]["note"])

    def test_foreign_and_damaged_frames(self):
        other_run = atr_encode(99, 2, 64)            # another test_id: never taken as this run's answer
        damaged = bytearray(atr_encode(7, 6, 64))
        damaged[30] ^= 0x10                          # damaged ANSWER (no NAK): counted as corrupted
        tr = FakeStream(extra={2: [other_run]})
        tr.delay = lambda seq: 0.0005
        orig_send = tr.send

        def send(frame):
            t = orig_send(frame)
            if int.from_bytes(frame[2:6], "big") == 6:  # replace the good answer of seq 6
                tr.q = deque([(tr.q[0][0], bytes(damaged))])
            return t
        tr.send = send
        rows, s = run(self.spec(), tr)
        self.assertEqual(s["n_foreign"], 1)
        self.assertEqual(s["n_corrupted"], 1)
        self.assertEqual([r["seq"] for r in rows if r["status"] == "corrupted"], [6])


class FakeModbusB:
    """Section 10 handshake as station B does it (REQ_TYPE 4 only)."""

    def __init__(self):
        self.h = [0] * 86
        self.i = [0] * 86
        self.last_seq = 0
        self.dup_ignored = 0
        self.writes = 0
        self.reads = 0

    def write_registers(self, address, values, device_id=1):
        self.writes += 1
        self.h[address:address + len(values)] = values
        seq = self.h[0]
        if seq == self.last_seq:
            self.dup_ignored += 1
            return Ok()
        self.last_seq = seq
        head = self.h[1:8]
        if crc16_ccitt(regs_to_bytes(head)) != self.h[8] or self.h[1] != 4:
            self.i[0:3] = [seq, 2, 1]
        else:
            n = self.h[16]
            resp = atr_respond(regs_to_bytes(self.h[17:17 + n // 2])[:n])
            regs = bytes_to_regs(resp)
            self.i[17:17 + len(regs)] = regs
            self.i[16] = len(resp)
            self.i[0:9] = [seq, 1, 0, seq, 0, 0, 0, 0, 0]
        self.i[9] = crc16_ccitt(regs_to_bytes(self.i[0:9]))
        return Ok()

    def read_input_registers(self, address, count=1, device_id=1):
        self.reads += 1
        return Ok(self.i[address:address + count])

    def close(self):
        pass


class Ok:
    def __init__(self, regs=None):
        self.registers = regs

    def isError(self):
        return False


class ModbusLogicTests(unittest.TestCase):
    def make(self, b):
        tr = ModbusTransport("x", poll_s=0.001)
        tr.c = b
        tr.seq = max(b.i[0], b.i[3])
        tr.open = lambda: None
        return tr

    def test_handshake_and_transactions(self):
        b = FakeModbusB()
        rows, s = run(RunSpec("modbus", 128, 200, 10, deadline_ms=100), self.make(b))
        self.assertEqual(s["n_ok"], 10)
        self.assertEqual(s["transactions_per_msg"], 2.0)   # 1 write + 1 read (the fake answers at once)

    def test_duplicate_write_is_ignored_by_b(self):
        b = FakeModbusB()
        rows, s = run(RunSpec("modbus", 64, 200, 20, fault="duplicate", fault_first=3, fault_every=5,
                              deadline_ms=100), self.make(b))
        self.assertEqual((s["n_ok"], s["n_duplicate"], b.dup_ignored), (20, 0, 4))

    def test_stale_registers_never_accepted(self):
        b = FakeModbusB()
        tr = self.make(b)
        run(RunSpec("modbus", 16, 200, 3, deadline_ms=100), tr, test_id=5)
        # B now holds the answer for REQ_SEQ 3. A transport that would reuse REQ_SEQ 3 must not take it.
        b2 = b
        tr2 = ModbusTransport("x", poll_s=0.001)
        tr2.c, tr2.seq = b2, 2                       # next REQ_SEQ = 3 = what B already answered
        rows, s = Run(RunSpec("modbus", 16, 200, 1, deadline_ms=50), tr2, 6).execute()
        self.assertEqual(s["n_ok"], 0)              # B ignored it as a duplicate; the old answer is test_id 5
        self.assertEqual(s["n_missing"], 1)


class CampaignTests(unittest.TestCase):
    def test_save_and_resume(self):
        with tempfile.TemporaryDirectory() as root:
            log = EventLog(None, echo=False)
            env = BenchEnv(root, log)
            env.make_transport = lambda p: FakeStream()
            plan = make_plan(protocols=["tcp", "udp"], sizes=[16], rates=[200], reps=1, count=5, faults=["none"],
                             deadline_ms=100)
            camp = Campaign(env, "t1", plan)
            stop = threading.Event()
            calls = []

            def stop_after_first(spec, st):
                calls.append(spec.key)
                stop.set()
            done, failed, skipped = run_campaign(env, camp, stop, on_run_done=stop_after_first)
            self.assertEqual((done, failed, skipped), (1, 0, 0))
            self.assertEqual([s.key for s in Campaign(env, "t1", plan).pending()], ["normal_udp_p16_r200_rep1"])
            done, failed, skipped = run_campaign(env, Campaign(env, "t1", plan), threading.Event())
            self.assertEqual((done, skipped), (1, 1))
            with open(os.path.join(root, "results", "bench", "t1", "summary.csv"), newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r["protocol"] for r in rows], ["tcp", "udp"])
            self.assertNotEqual(rows[0]["test_id"], rows[1]["test_id"])
            self.assertTrue(rows[0]["achieved_rate_msg_s"])
            with open(os.path.join(root, "results", "bench", "t1", "runs", "normal_tcp_p16_r200_rep1.csv")) as f:
                text = f.read()
            self.assertIn("# achieved_rate_msg_s:", text)
            self.assertIn("# date_start:", text)
            self.assertIn("# fw_b:", text)
            with self.assertRaises(ValueError):           # same name, other plan: refused
                Campaign(env, "t1", dict(plan, count=6))


class PlanTests(unittest.TestCase):
    def test_first_rep_runs_only_later_reps(self):
        from s7gw.bench.campaign import plan_specs
        plan = make_plan("fault", reps=3, first_rep=2)
        specs = plan_specs(plan)
        self.assertEqual(len(specs), 48)                                   # 6 protocols x 4 faults x reps 2, 3
        self.assertEqual({s.rep for s in specs}, {2, 3})
        self.assertIn("fault-omit_serial_p64_r10_rep2", {s.key for s in specs})

    def test_old_plans_unchanged(self):
        # first_rep is only stored when given, so plan.json files written before it existed still match
        self.assertNotIn("first_rep", make_plan("fault"))
        with open(os.path.join(os.path.dirname(__file__), "..", "..", "results", "bench", "faults", "plan.json")) as f:
            import json
            self.assertEqual(json.load(f), make_plan("fault"))

    def test_first_rep_out_of_range(self):
        with self.assertRaises(ValueError):
            make_plan("fault", reps=3, first_rep=4)


class JunkCounterTests(unittest.TestCase):
    def test_counts_instead_of_one_line_each(self):
        log = EventLog(None, echo=False)
        lines = []
        log.write = lambda link, d, **f: lines.append(f)
        j = JunkCounter("serial", log)
        for _ in range(1000):
            j.add(b',"state":"Idle"}', "not_json")
        self.assertEqual(len(lines), 1)                   # the first piece at once
        j.flush(force=True)
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[1]["count"], 999)
        self.assertEqual(j.total, 1000)


class FakeBench:
    def __init__(self):
        self.running = False
        self.started = []
        self.stopped = False

    def status(self):
        return {"state": "running" if self.running else "idle"}

    def start_single(self, *a):
        self.started.append(a)
        return "single_x"

    def start(self, name, plan):
        self.started.append((name, plan["preset"]))

    def stop(self):
        self.stopped = True


class OperatorBenchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from s7gw.opcmd import Operator

        class GW:
            state = "Idle"
        self.bench = FakeBench()
        self.op = Operator(GW(), EventLog(None, echo=False), EventLog(None, echo=False), bench=self.bench)

    async def test_validation(self):
        from s7gw.opcmd import validate_fields
        good = {"protocol": "tcp", "payload_len": 64, "rate": 10, "count": 500, "fault": "none"}
        self.assertIsNone(validate_fields("bench_run", good)[1])
        self.assertEqual(validate_fields("bench_run", dict(good, payload_len=32))[1], "out_of_range")
        self.assertEqual(validate_fields("bench_run", dict(good, protocol="http"))[1], "out_of_range")
        self.assertEqual(validate_fields("bench_run", dict(good, rate="10"))[1], "bad_field")
        self.assertEqual(validate_fields("bench_matrix", {"preset": "normal", "campaign": "a/b"})[1], "out_of_range")
        self.assertIsNone(validate_fields("bench_matrix", {"preset": "fault", "campaign": "f_1"})[1])

    async def test_needs_benchmark_mode_and_one_at_a_time(self):
        body = '{"protocol":"udp","payload_len":16,"rate":50,"count":20,"fault":"omit"}'
        r = await self.op.handle_http("bench_run", body)
        self.assertEqual(r["reason"], "bad_state")                         # still production mode
        await self.op.handle_http("set_mode", '{"mode":"benchmark"}')
        r = await self.op.handle_http("bench_run", body)
        self.assertEqual(r["status"], "accepted")
        self.assertEqual(self.bench.started[0], ("udp", 16, 50, 20, "omit"))
        self.bench.running = True
        r = await self.op.handle_http("bench_matrix", '{"preset":"normal","campaign":"m"}')
        self.assertEqual(r["reason"], "bad_state")                         # one benchmark at a time
        r = await self.op.handle_http("set_mode", '{"mode":"production"}')
        self.assertEqual(r["reason"], "bad_state")                         # no mode change while running
        r = await self.op.handle_http("start", '{"target":5,"cycle_ms":100,"inspect_ms":50,"N":7,"K":3}')
        self.assertEqual(r["reason"], "bad_state")                         # no production in benchmark mode
        r = await self.op.handle_http("bench_stop", "{}")
        self.assertEqual(r["status"], "accepted")
        self.assertTrue(self.bench.stopped)


if __name__ == "__main__":
    unittest.main()
