"""Operator commands (Req. I, X): one checker and one executor used by BOTH the web page (HTTP)
and MQTT, so a bad command is rejected the same way on either path.

Nothing here computes a verdict. It only asks the gateway core to do things and reports back.
A rejected command is never executed, and every command (good or bad) is written to the
operator command log. The shared secret (token) is never written anywhere."""
import asyncio
import hmac
import json
import re
from collections import OrderedDict

from .core import (IDLE, FAULT, Rejected, NoAck, NoCompletion, LinkDown, _is_u32)

MODES = ("production", "benchmark")
BENCH_PROTOCOLS = ("serial", "tcp", "udp", "mqtt_qos0", "mqtt_qos1", "modbus")
BENCH_FAULTS = ("none", "omit", "duplicate", "corrupt", "disconnect")
BENCH_PRESETS = ("normal", "fault", "smoke", "smoke_fault")
CAMPAIGN_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")

# action -> {field: (min, max)}  (whole numbers)
SPEC = {
    "set_mode": {},
    "start": {"target": (1, 65535), "cycle_ms": (10, 60000), "inspect_ms": (0, 60000),
              "N": (1, 65535), "K": (0, 65535)},
    "pause": {}, "resume": {}, "stop": {},
    "bench_run": {"payload_len": (16, 128), "rate": (1, 200), "count": (1, 10000)},
    "bench_matrix": {},
    "bench_stop": {},
}
# action -> {field: allowed text values}
CHOICES = {
    "set_mode": {"mode": MODES},
    "bench_run": {"protocol": BENCH_PROTOCOLS, "fault": BENCH_FAULTS},
    "bench_matrix": {"preset": BENCH_PRESETS},
}
MAX_RAW = 1024        # an operator command is far smaller than this; bigger = malformed
DEDUP_KEEP = 256      # remembered cmd_ids (duplicate prevention, Req. VIII)
KNOWN_REASONS = {"bad_json", "bad_type", "bad_field", "out_of_range", "bad_state", "unauthorized"}


def validate_fields(action, body):
    """Check the action and its fields. Returns (clean_fields, None, None) or (None, reason, detail)."""
    if action not in SPEC:
        return None, "bad_type", "unknown action"
    if not isinstance(body, dict):
        return None, "bad_json", "body is not a JSON object"
    clean = {}
    for name, allowed in CHOICES.get(action, {}).items():
        v = body.get(name)
        if not isinstance(v, str):
            return None, "bad_field", f"{name} must be text"
        if v not in allowed:
            return None, "out_of_range", f"{name} must be one of: {', '.join(allowed)}"
        clean[name] = v
    if action == "bench_matrix":
        v = body.get("campaign")
        if not isinstance(v, str):
            return None, "bad_field", "campaign must be text"
        if not CAMPAIGN_RE.match(v):
            return None, "out_of_range", "campaign: 1-40 letters, digits, _ or -"
        clean["campaign"] = v
    for name, (lo, hi) in SPEC[action].items():
        v = body.get(name)
        if v is None:
            return None, "bad_field", f"{name} is missing"
        if not isinstance(v, int) or isinstance(v, bool):
            return None, "bad_field", f"{name} must be a whole number"
        if not lo <= v <= hi:
            return None, "out_of_range", f"{name} must be {lo}..{hi}"
        clean[name] = v
    if action == "bench_run" and clean["payload_len"] not in (16, 64, 128):
        return None, "out_of_range", "payload_len must be 16, 64 or 128"
    return clean, None, None


def redact(raw: str, secret=None, limit=200) -> str:
    """Raw command text for the log: the token value is hidden, then cut to `limit` characters."""
    raw = re.sub(r'("token"\s*:\s*)("(?:[^"\\]|\\.)*"?|[^,}\s]*)', r'\1"***"', raw)
    if secret:
        raw = raw.replace(secret, "***")
    return raw[:limit]


class Operator:
    def __init__(self, gw, log, cmdlog, token=None, bench=None):
        self.gw, self.log, self.cmdlog = gw, log, cmdlog
        self.token = token
        self.bench = bench                 # BenchManager, or None (benchmark not available)
        self.mode = "production"
        self.params = None                 # settings of the last start, shown to the operator
        self.lock = asyncio.Lock()         # one start/pause/resume/set_mode at a time
        self.seen = OrderedDict()          # cmd_id -> the ack we sent (MQTT duplicates)
        self._ev_list = None
        self._ev_idx = 0
        self._ev_fault = None

    # ---------------- status ----------------
    def full_status(self) -> dict:
        s = {"v": 1}
        s.update(self.gw.status())
        s["mode"] = self.mode
        s["params"] = self.params
        s["bench"] = self.bench.status() if self.bench else None
        s["ts_ms"] = int(self.log.now() * 1000)
        return s

    def new_events(self):
        """Part results and faults not yet announced (for the WebSocket and s7/gw/event)."""
        gw, out = self.gw, []
        if gw.results is not self._ev_list:     # a new batch replaced the list
            self._ev_list, self._ev_idx = gw.results, 0
        while self._ev_idx < len(gw.results):
            jid, pid, verdict = gw.results[self._ev_idx]
            out.append({"v": 1, "type": "part_result", "job_id": jid, "part_id": pid, "verdict": verdict})
            self._ev_idx += 1
        if gw.state == FAULT and self._ev_fault != gw.batch_no:
            self._ev_fault = gw.batch_no
            out.append({"v": 1, "type": "fault", "reason": gw.fault_reason})
        return out

    # ---------------- execute (already validated) ----------------
    async def execute(self, action, fields):
        if action in ("stop", "bench_stop"):    # stop must work even while a start is waiting
            return await self._run(action, fields)
        async with self.lock:
            return await self._run(action, fields)

    def _result(self, status, reason=None, detail=None):
        r = {"status": status}
        if reason:
            r["reason"] = reason
        if detail:
            r["detail"] = detail
        r["state"] = self.gw.state
        return r

    async def _run(self, action, f):
        gw = self.gw
        try:
            if action == "set_mode":
                if gw.state != IDLE:
                    return self._result("rejected", "bad_state", "the mode can only change while Idle")
                if self.bench and self.bench.running:
                    return self._result("rejected", "bad_state", "a benchmark is running; stop it first")
                self.mode = f["mode"]
                return self._result("accepted")
            if action.startswith("bench_"):
                return self._bench(action, f)
            if action == "start":
                if self.mode != "production":
                    return self._result("rejected", "bad_state",
                                        "Benchmarking mode: switch to production to start a batch")
                self.params = dict(f)
                await gw.start_batch(f["target"], f["cycle_ms"], f["inspect_ms"], f["N"], f["K"])
            elif action == "pause":
                await gw.pause()
            elif action == "resume":
                await gw.resume()
            elif action == "stop":
                await gw.stop()
            return self._result("accepted")
        except Rejected as e:
            word = str(e).split(" ")[0]
            if word in KNOWN_REASONS:
                return self._result("rejected", word, str(e))
            return self._result("rejected", "device_rejected", str(e))
        except TimeoutError as e:               # devices were not ready in time
            return self._result("rejected", "device_not_ready", str(e))
        except (NoAck, NoCompletion, LinkDown) as e:
            return self._result("rejected", "device_error", str(e))

    def _bench(self, action, f):
        b = self.bench
        if b is None:
            return self._result("rejected", "device_not_ready", "the benchmark is not available in this gateway")
        if action == "bench_stop":
            if not b.running:
                return self._result("rejected", "bad_state", "no benchmark is running")
            b.stop()
            return self._result("accepted", detail="stops after the current message; that run is not saved")
        if self.mode != "benchmark":
            return self._result("rejected", "bad_state", "switch to Benchmarking mode first")
        if self.gw.state != IDLE:
            return self._result("rejected", "bad_state", "production is not Idle")
        if b.running:
            return self._result("rejected", "bad_state", "a benchmark is already running")
        try:
            if action == "bench_run":
                name = b.start_single(f["protocol"], f["payload_len"], f["rate"], f["count"], f["fault"])
            else:
                from .bench.campaign import make_plan
                name = f["campaign"]
                b.start(name, make_plan(f["preset"]))
        except (ValueError, RuntimeError) as e:
            return self._result("rejected", "bad_state", str(e))
        return self._result("accepted", detail=f"campaign {name}")

    # ---------------- logging ----------------
    def _record(self, source, who, action, cmd_id, result, raw):
        rejected = result["status"] != "accepted"
        self.cmdlog.write("op", "cmd", source=source, who=who, action=action, cmd_id=cmd_id,
                          status=result["status"], reason=result.get("reason"),
                          detail=result.get("detail"), dup=bool(result.get("dup")),
                          raw=redact(raw, self.token))
        if rejected:
            self.log.say(f"operator command REJECTED ({source}, {who}): action={action} "
                         f"reason={result.get('reason')} {result.get('detail') or ''}".rstrip())
        else:
            self.log.say(f"operator command accepted ({source}): action={action} cmd_id={cmd_id}")

    # ---------------- HTTP ----------------
    async def handle_http(self, action, raw_text, who="?"):
        """raw_text is the request body as text. Returns the result dict."""
        raw_text = raw_text or ""
        body, result = None, None
        if len(raw_text.encode("utf-8", "replace")) > MAX_RAW:
            result = self._result("rejected", "bad_json", "body too large")
        elif raw_text.strip() == "":
            body = {}
        else:
            try:
                body = json.loads(raw_text)
            except ValueError:
                result = self._result("rejected", "bad_json", "body is not valid JSON")
        if result is None:
            fields, reason, detail = validate_fields(action, body)
            result = self._result("rejected", reason, detail) if reason else await self.execute(action, fields)
        self._record("http", who, action, None, result, raw_text)
        return result

    # ---------------- MQTT ----------------
    async def handle_mqtt(self, payload: bytes, who="mqtt"):
        """One message from s7/op/cmd. Returns the ack to publish on s7/op/ack (always one)."""
        ack = await self._mqtt_checks(payload)
        raw = payload[:MAX_RAW * 2].decode("utf-8", "replace")
        a = ack.pop("_action", None)
        self._record("mqtt", who, a, ack.get("cmd_id"), ack, raw)
        return {"v": 1, "type": "ack", **ack}

    async def _mqtt_checks(self, payload):
        def rej(reason, detail, cmd_id=None, action=None):
            r = self._result("rejected", reason, detail)
            if cmd_id is not None:
                r["cmd_id"] = cmd_id
            r["_action"] = action
            return r

        if len(payload) > MAX_RAW:
            return rej("bad_json", "message too large")
        try:
            msg = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return rej("bad_json", "not valid JSON")
        if not isinstance(msg, dict):
            return rej("bad_json", "not a JSON object")
        cmd_id = msg.get("cmd_id") if _is_u32(msg.get("cmd_id")) else None
        action = msg.get("action") if isinstance(msg.get("action"), str) else None
        # 1. authentication first: nothing else is looked at without the right token
        tok = msg.get("token")
        if (self.token is None or not isinstance(tok, str) or
                not hmac.compare_digest(tok.encode(), self.token.encode())):
            return rej("unauthorized", "missing or wrong token", cmd_id, action)
        # 2. format
        if msg.get("v") != 1:
            return rej("bad_field", "v must be 1", cmd_id, action)
        if cmd_id is None:
            return rej("bad_field", "cmd_id must be a whole number 0..4294967295", None, action)
        # 3. duplicate: same id again is answered again but NOT executed again
        if cmd_id in self.seen:
            prev = dict(self.seen[cmd_id])
            prev["dup"] = True
            prev["_action"] = action
            return prev
        if action not in SPEC:
            r = rej("bad_type", "unknown action", cmd_id, action)
        else:
            fields, reason, detail = validate_fields(action, msg)
            r = rej(reason, detail, cmd_id, action) if reason else None
            if r is None:
                r = await self.execute(action, fields)
                r["cmd_id"] = cmd_id
                r["_action"] = action
        stored = {k: v for k, v in r.items() if k != "_action"}
        self.seen[cmd_id] = stored
        while len(self.seen) > DEDUP_KEEP:
            self.seen.popitem(last=False)
        return r
