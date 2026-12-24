"""A campaign = a list of runs (the test matrix) saved in one folder, resumable:

  results/bench/<campaign>/plan.json          what the campaign is (checked again on resume)
  results/bench/<campaign>/runs/<key>.csv     one row per message (raw), '#' lines on top = metadata
  results/bench/<campaign>/summary.csv        one row per finished run: metadata + statistics

A run is written only when it has finished (to a .tmp file, then renamed), and its summary row is
added right after. Resume = start the same campaign again: runs that already have both are skipped.
A run that was stopped half-way left nothing behind and is simply run again.

Order: repetition 1 of every condition, then repetition 2, then 3. So slow changes in the Wi-Fi
(a microwave, people walking by) are spread over all conditions instead of hitting one of them."""
import csv
import json
import os
import platform
import re
import socket
import subprocess
import time
from datetime import datetime

from .runner import FAULTS, Run, RunAborted, RunSpec
from .stats import ROW_FIELDS
from .transports import (PROTOCOLS, ModbusTransport, MqttTransport, SerialTransport, TcpTransport,
                         UdpTransport)

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")

PRESETS = {
    # the full test matrix: 6 protocols x 3 sizes x 2 rates x 3 repetitions = 108 runs of 500 messages
    "normal": {"protocols": list(PROTOCOLS), "sizes": [16, 64, 128], "rates": [10, 50], "reps": 3, "count": 500,
               "faults": ["none"]},
    # controlled faults: every protocol x every fault, 64 B at 10 msg/s, 500 messages, a fault every 50
    "fault": {"protocols": list(PROTOCOLS), "sizes": [64], "rates": [10], "reps": 1, "count": 500,
              "faults": ["omit", "duplicate", "corrupt", "disconnect"], "fault_first": 25, "fault_every": 50},
    # quick checks of the whole chain (not results for the report)
    "smoke": {"protocols": list(PROTOCOLS), "sizes": [64], "rates": [10], "reps": 1, "count": 20,
              "faults": ["none"]},
    "smoke_fault": {"protocols": list(PROTOCOLS), "sizes": [64], "rates": [10], "reps": 1, "count": 20,
                    "faults": ["omit", "duplicate", "corrupt", "disconnect"], "fault_first": 5, "fault_every": 7},
}
PLAN_DEFAULTS = {"fault_first": 25, "fault_every": 50, "deadline_ms": 1000}

META_FIELDS = ["run_key", "campaign", "protocol", "payload_len", "rate_req_msg_s", "rep", "count", "kind", "fault",
               "fault_first", "fault_every", "deadline_ms", "test_id", "date_start", "date_end", "gw_commit",
               "fw_a", "fw_b", "b_rssi_dbm_start", "b_rssi_dbm_end", "b_host", "conditions"]
STAT_FIELDS = ["achieved_rate_msg_s", "duration_s", "n_requests", "n_ok", "success_pct", "n_missing", "n_corrupted",
               "n_duplicate", "n_out_of_order_or_late", "n_late", "n_out_of_order", "n_foreign", "n_bad_frame",
               "injected", "rtt_mean_ms", "rtt_median_ms", "rtt_p95_ms", "rtt_std_ms", "jitter_ms", "rtt_min_ms",
               "rtt_max_ms", "goodput_B_s", "delivery_mean_ms", "transactions_per_msg", "send_late_p95_ms",
               "send_late_max_ms", "n_disconnects", "n_recoveries", "recovery_mean_s", "recovery_max_s",
               "recovery_list_s"]
SUMMARY_FIELDS = META_FIELDS + STAT_FIELDS


def make_plan(preset=None, **over):
    plan = dict(PLAN_DEFAULTS)
    if preset:
        if preset not in PRESETS:
            raise ValueError(f"unknown preset {preset}")
        plan.update(PRESETS[preset])
        plan["preset"] = preset
    plan.update({k: v for k, v in over.items() if v is not None})
    for p in plan["protocols"]:
        if p not in PROTOCOLS:
            raise ValueError(f"unknown protocol {p}")
    for f in plan["faults"]:
        if f not in FAULTS:
            raise ValueError(f"unknown fault {f}")
    # first_rep (optional): run only repetitions first_rep..reps, e.g. to add reps 2-3 to a campaign that
    # already has rep 1, in a NEW campaign folder. Only stored in the plan when given, so older plan.json
    # files (which do not have it) still match on resume.
    fr = plan.get("first_rep", 1)
    if not (isinstance(fr, int) and 1 <= fr <= plan["reps"]):
        raise ValueError(f"first_rep must be 1..reps ({plan['reps']})")
    return plan


def plan_specs(plan):
    out = []
    for rep in range(plan.get("first_rep", 1), plan["reps"] + 1):
        for proto in plan["protocols"]:
            for size in plan["sizes"]:
                for rate in plan["rates"]:
                    for fault in plan["faults"]:
                        out.append(RunSpec(proto, size, rate, plan["count"], rep, fault, plan["fault_first"],
                                           plan["fault_every"], plan["deadline_ms"]))
    return out


def git_commit(folder):
    def git(*a):
        try:
            return subprocess.run(["git", *a], cwd=folder, capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:
            return ""
    rev = git("rev-parse", "--short=7", "HEAD") or "unknown"
    if git("status", "--porcelain", "--untracked-files=no", "--", "."):
        rev += "-dirty"
    return rev


class TestIds:
    """test_id for each run, never repeated (saved to disk), range 1..0x7AFF (docs/messages.md 2).
    A different test_id per run means an answer left over from an earlier run is recognised as foreign."""

    def __init__(self, path):
        self.path = path

    def next(self):
        n = 1
        if os.path.exists(self.path):
            with open(self.path, "r", encoding="utf-8") as f:
                n = json.load(f)["next_test_id"]
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"next_test_id": n % 0x7AFF + 1}, f)
        return n


class BenchEnv:
    """Everything a run needs from the gateway: links, addresses, logins, the devices' heartbeats."""

    def __init__(self, root, log, serial_link=None, b_host="station-b.local", mqtt=None, peer_a=None, peer_b=None,
                 modbus_poll_ms=10.0):
        self.root, self.log = root, log
        self.serial_link, self.b_host, self.mqtt = serial_link, b_host, mqtt
        self.peer_a, self.peer_b = peer_a, peer_b
        self.modbus_poll_ms = modbus_poll_ms
        self.out_root = os.path.join(root, "results", "bench")
        self.ids = TestIds(os.path.join(root, "gateway", "state", "bench_test_ids.json"))
        self._b_ip = None

    def b_ip(self):
        if self._b_ip is None:  # resolve once (mDNS lookups are slow); UDP must not look it up per datagram
            self._b_ip = socket.getaddrinfo(self.b_host, None, socket.AF_INET)[0][4][0]
        return self._b_ip

    def make_transport(self, protocol):
        if protocol == "serial":
            if self.serial_link is None:
                raise ConnectionError("no serial link to A")
            return SerialTransport(self.serial_link)
        if protocol == "tcp":
            return TcpTransport(self.b_ip())
        if protocol == "udp":
            return UdpTransport(self.b_ip())
        if protocol in ("mqtt_qos0", "mqtt_qos1"):
            if not self.mqtt:
                raise ConnectionError("no MQTT login (gateway/secrets.json)")
            m = self.mqtt
            return MqttTransport(m["host"], m["port"], m["user"], m["password"], int(protocol[-1]))
        if protocol == "modbus":
            return ModbusTransport(self.b_ip(), poll_s=self.modbus_poll_ms / 1000.0)
        raise ValueError(protocol)

    def device_meta(self):
        def fw(p):
            return (p.hb_msg or {}).get("fw") if p is not None else None
        rssi = (self.peer_b.hb_msg or {}).get("rssi") if self.peer_b is not None else None
        return {"fw_a": fw(self.peer_a), "fw_b": fw(self.peer_b), "rssi": rssi}


class Campaign:
    def __init__(self, env, name, plan):
        if not NAME_RE.match(name):
            raise ValueError("campaign name: 1-40 letters, digits, _ or -")
        self.env, self.name, self.plan = env, name, plan
        self.dir = os.path.join(env.out_root, name)
        self.runs_dir = os.path.join(self.dir, "runs")
        self.summary_path = os.path.join(self.dir, "summary.csv")
        os.makedirs(self.runs_dir, exist_ok=True)
        plan_path = os.path.join(self.dir, "plan.json")
        if os.path.exists(plan_path):
            with open(plan_path, "r", encoding="utf-8") as f:
                old = json.load(f)
            if old != plan:
                raise ValueError(f"campaign '{name}' already exists with a different plan; use another name")
        else:
            with open(plan_path, "w", encoding="utf-8") as f:
                json.dump(plan, f, indent=2)

    def specs(self):
        return plan_specs(self.plan)

    def done_keys(self):
        if not os.path.exists(self.summary_path):
            return set()
        with open(self.summary_path, "r", encoding="utf-8", newline="") as f:
            keys = {r["run_key"] for r in csv.DictReader(f)}
        return {k for k in keys if os.path.exists(os.path.join(self.runs_dir, k + ".csv"))}

    def pending(self):
        done = self.done_keys()
        return [s for s in self.specs() if s.key not in done]

    # ---------------- saving ----------------
    @staticmethod
    def _fmt(v):
        if v is None:
            return ""
        if isinstance(v, float):
            return f"{v:.6f}".rstrip("0").rstrip(".") if v == v else ""
        return v

    def save(self, spec, rows, meta, stats):
        path = os.path.join(self.runs_dir, spec.key + ".csv")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write("# S7 benchmark raw data: one row per request (status ok/corrupted/missing) plus one row per\n")
            f.write("# extra event (duplicate, late, out_of_order, foreign, bad_frame, disconnect, recovered).\n")
            f.write("# Times in s from the start of the run, gateway perf_counter (one clock). See docs/benchmark.md.\n")
            for k in META_FIELDS:
                f.write(f"# {k}: {meta.get(k, '')}\n")
            for k in ("achieved_rate_msg_s", "n_requests", "n_ok", "success_pct", "rtt_median_ms", "rtt_p95_ms"):
                f.write(f"# {k}: {self._fmt(stats.get(k))}\n")
            w = csv.DictWriter(f, fieldnames=ROW_FIELDS)
            w.writeheader()
            for r in rows:
                w.writerow({k: self._fmt(r.get(k)) for k in ROW_FIELDS})
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        new = not os.path.exists(self.summary_path)
        if not new:
            with open(self.summary_path, "r", encoding="utf-8", newline="") as f:
                header = next(csv.reader(f), [])
            if header != SUMMARY_FIELDS:
                raise RuntimeError(f"{self.summary_path} has other columns; start a new campaign")
        with open(self.summary_path, "a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=SUMMARY_FIELDS)
            if new:
                w.writeheader()
            w.writerow({k: self._fmt({**meta, **stats}.get(k)) for k in SUMMARY_FIELDS})
            f.flush()
            os.fsync(f.fileno())
        return path


def run_campaign(env, campaign, stop=None, on_progress=None, on_run_done=None, max_failures=2):
    """Runs every pending run of the campaign. Returns (done, failed, skipped_before) counts.
    Runs in a worker thread (blocking). Stops after `max_failures` failed runs in a row."""
    log = env.log
    gw_commit = git_commit(os.path.join(env.root, "gateway"))
    all_specs = campaign.specs()
    pending = campaign.pending()
    skipped = len(all_specs) - len(pending)
    log.say(f"BENCH campaign '{campaign.name}': {len(all_specs)} runs planned, {skipped} already done, "
            f"{len(pending)} to do. Folder: {campaign.dir}")
    done = failed = fails_in_row = 0
    for i, spec in enumerate(pending):
        if stop is not None and stop.is_set():
            break
        index = skipped + i + 1
        test_id = env.ids.next()
        dev = env.device_meta()
        meta = {"run_key": spec.key, "campaign": campaign.name, "protocol": spec.protocol,
                "payload_len": spec.payload_len, "rate_req_msg_s": spec.rate, "rep": spec.rep, "count": spec.count,
                "kind": spec.kind, "fault": spec.fault,
                "fault_first": spec.fault_first if spec.fault != "none" else "",
                "fault_every": spec.fault_every if spec.fault != "none" else "",
                "deadline_ms": spec.deadline_ms, "test_id": test_id,
                "date_start": datetime.now().isoformat(timespec="seconds"), "gw_commit": gw_commit,
                "fw_a": dev["fw_a"], "fw_b": dev["fw_b"], "b_rssi_dbm_start": dev["rssi"], "b_host": env.b_host}
        state = {"index": index, "total": len(all_specs), "key": spec.key, "count": spec.count, "sent": 0,
                 "counts": {}, "last_rtt_ms": None}

        def progress(sent, counts, rtt, state=state):
            state.update(sent=sent, counts=dict(counts), last_rtt_ms=rtt)
            if on_progress:
                on_progress(state)

        if on_progress:
            on_progress(state)
        log.write("bench", "evt", event="run_start", **{k: meta[k] for k in ("run_key", "test_id", "campaign")})
        log.say(f"BENCH run {index}/{len(all_specs)} {spec.key} (test_id {test_id}) ...")
        tr = None
        try:
            tr = env.make_transport(spec.protocol)
            tr.open()
            cond = {"python": platform.python_version(), "os": platform.platform(terse=True), **tr.info()}
            meta["conditions"] = json.dumps(cond, separators=(",", ":"))
            rows, stats = Run(spec, tr, test_id, stop, progress).execute()
        except (RunAborted, ConnectionError, OSError) as e:
            if stop is not None and stop.is_set():   # the operator stopped it: not a failure
                log.write("bench", "evt", event="run_stopped", run_key=spec.key)
                log.say(f"BENCH run {spec.key} stopped by the operator, NOT saved (it is redone on resume)")
                break
            failed += 1
            fails_in_row += 1
            log.write("bench", "evt", event="run_failed", run_key=spec.key, error=str(e))
            log.say(f"BENCH run {spec.key} NOT saved: {e}")
            if fails_in_row >= max_failures:
                log.say(f"BENCH campaign paused after {fails_in_row} failed runs in a row. Fix the link, then "
                        f"start the same campaign again to resume.")
                break
            time.sleep(1.0)
            continue
        finally:
            if tr is not None:
                tr.close()
        fails_in_row = 0
        dev = env.device_meta()
        meta["date_end"] = datetime.now().isoformat(timespec="seconds")
        meta["b_rssi_dbm_end"] = dev["rssi"]
        path = campaign.save(spec, rows, meta, stats)
        done += 1
        log.write("bench", "evt", event="run_done", run_key=spec.key, file=path,
                  **{k: stats[k] for k in ("n_ok", "n_missing", "n_corrupted", "n_duplicate", "rtt_median_ms",
                                           "achieved_rate_msg_s")})
        log.say(f"BENCH done {spec.key}: ok {stats['n_ok']}/{stats['n_requests']}, missing {stats['n_missing']}, "
                f"corrupted {stats['n_corrupted']}, dup {stats['n_duplicate']}, late {stats['n_out_of_order_or_late']}, "
                f"RTT median {stats['rtt_median_ms']} ms p95 {stats['rtt_p95_ms']} ms, "
                f"achieved {stats['achieved_rate_msg_s']} msg/s")
        if on_run_done:
            on_run_done(spec, stats)
    return done, failed, skipped
