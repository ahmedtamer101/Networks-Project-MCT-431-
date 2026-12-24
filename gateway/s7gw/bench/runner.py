"""One benchmark run: `count` ATR requests over one transport, stop-and-wait, paced at `rate`.

Stop-and-wait: one request is outstanding at a time. The next one is sent at
    max(previous scheduled time + 1/rate, end of the previous request)
so the requested rate is never exceeded and there is no burst to "catch up" after a slow answer.
The ACHIEVED rate is computed afterwards from the real send times (stats.py).

Controlled faults (docs/benchmark.md), injected by the gateway at seq = fault_first, then every fault_every:
  omit        the request is not sent at all          -> expected: counted as missing
  duplicate   the same request is sent twice          -> expected: 2nd answer counted as duplicate and
                                                          not used (Modbus: B ignores the repeated REQ_SEQ)
  corrupt     one payload bit flipped AFTER the CRC   -> expected: device NAKs it, counted as corrupted
  disconnect  the gateway closes the connection and   -> expected: recovery time measured from the close
              opens it again just before the request     to the first correct answer"""
from dataclasses import dataclass, asdict

from s7proto import AtrStatus, atr_check, atr_encode, atr_nak_decode
from s7proto.atr import HEADER_LEN

from .stats import summarize
from .timing import PreciseTiming, now, sleep_until

FAULTS = ("none", "omit", "duplicate", "corrupt", "disconnect")


class RunAborted(Exception):
    """Stopped by the operator, or the link could not be (re)opened. The run is not saved."""


@dataclass(frozen=True)
class RunSpec:
    protocol: str
    payload_len: int
    rate: int
    count: int
    rep: int = 1
    fault: str = "none"
    fault_first: int = 25
    fault_every: int = 50
    deadline_ms: int = 1000

    @property
    def kind(self):
        return "normal" if self.fault == "none" else "fault"

    @property
    def key(self):
        k = "normal" if self.fault == "none" else f"fault-{self.fault}"
        return f"{k}_{self.protocol}_p{self.payload_len}_r{self.rate}_rep{self.rep}"

    def fault_at(self, seq):
        return (self.fault != "none" and seq >= self.fault_first
                and (seq - self.fault_first) % max(1, self.fault_every) == 0)

    def as_dict(self):
        return asdict(self)


def corrupt_after_crc(frame: bytes) -> bytes:
    """Flip one bit in the middle of the payload. The CRC was computed before, so it no longer matches."""
    b = bytearray(frame)
    plen = len(frame) - HEADER_LEN - 2
    b[HEADER_LEN + plen // 2] ^= 0x01
    return bytes(b)


class Run:
    def __init__(self, spec: RunSpec, transport, test_id: int, stop=None, progress=None):
        self.spec, self.tr, self.test_id = spec, transport, test_id
        self.stop, self.progress = stop, progress
        self.rows = []
        self.by_seq = {}
        self.answered = set()   # seqs whose answer was used or reported late: later copies = duplicate
        self.cur = None         # the request row waiting for its answer
        self.next_seq = 0
        self.t0 = 0.0

    # ---------------- answers ----------------
    def _event(self, status, t_rx, seq="", note=""):
        self.rows.append({"seq": seq, "t_recv_abs": t_rx, "status": status, "note": note})

    def on_frame(self, frame: bytes, t_rx: float) -> bool:
        """Classify one answer. Returns True when it settles the request that is waiting."""
        nak = atr_nak_decode(frame)
        if nak is not None:
            tid, seq, is_echo, st = nak.test_id, nak.seq, False, nak.status
        else:
            info = atr_check(frame)
            if info.status != AtrStatus.OK:
                # The answer itself is damaged: its seq cannot be trusted.
                if self.cur is not None and self.cur["status"] == "missing":
                    self.cur.update(status="corrupted", t_recv_abs=t_rx, nak_status="",
                                    note=f"damaged answer ({info.status.name})")
                    return True
                self._event("bad_frame", t_rx, note=f"{info.status.name}, {len(frame)} bytes")
                return False
            tid, seq, is_echo, st = info.test_id, info.seq, True, None
        if tid != self.test_id:
            self._event("foreign", t_rx, seq, f"test_id {tid} is not this run's {self.test_id}")
            return False
        cur = self.cur
        if cur is not None and seq == cur["seq"] and cur["status"] == "missing":
            cur["t_recv_abs"] = t_rx
            if is_echo:
                cur["status"] = "ok"
            else:
                cur.update(status="corrupted", nak_status=st.name, note="device sent a NAK")
            return True
        if seq in self.answered:
            self._event("duplicate", t_rx, seq, "NAK" if not is_echo else "")
        elif seq >= self.next_seq:
            self._event("out_of_order", t_rx, seq, "answer for a request not sent yet")
        else:
            self.answered.add(seq)
            row = self.by_seq.get(seq)
            if row is not None:
                late_ms = (t_rx - row["t_send_abs"]) * 1000
                row["note"] = (row["note"] + f" late answer after {late_ms:.1f} ms").strip()
                self._event("late", t_rx, seq, f"{late_ms:.1f} ms after send")
            else:
                self._event("late", t_rx, seq)
        return False

    # ---------------- the run ----------------
    def execute(self):
        sp, tr = self.spec, self.tr
        period = 1.0 / sp.rate
        deadline_s = sp.deadline_ms / 1000.0
        recover_from = None
        counts = {"ok": 0, "missing": 0, "corrupted": 0}
        with PreciseTiming():
            self.t0 = now()
            t_next = self.t0 + 0.02
            for seq in range(sp.count):
                if self.stop is not None and self.stop.is_set():
                    raise RunAborted("stopped by the operator")
                sleep_until(t_next)
                t_sched = t_next
                fault = sp.fault if sp.fault_at(seq) else "none"
                frame = atr_encode(self.test_id, seq, sp.payload_len)
                copies = 1
                if fault == "disconnect":
                    t_int = now()
                    self._event("disconnect", None, seq, "planned: gateway closed the connection")
                    self.rows[-1]["t_send_abs"] = t_int
                    try:
                        tr.reconnect(stop=self.stop)
                    except ConnectionError as e:
                        raise RunAborted(str(e))
                    recover_from = recover_from or t_int
                elif fault == "omit":
                    copies = 0
                elif fault == "duplicate":
                    copies = 2
                elif fault == "corrupt":
                    frame = corrupt_after_crc(frame)
                row = {"seq": seq, "t_sched_abs": t_sched, "status": "missing", "fault": fault, "nak_status": "",
                       "note": "not sent (omit)" if copies == 0 else ""}
                self.rows.append(row)
                self.by_seq[seq] = row
                self.cur, self.next_seq = row, seq + 1
                res = tr.exchange(frame, copies, deadline_s, self.on_frame)
                self.cur = None
                row["t_send_abs"] = res["t_send"]
                row["t_delivery_ms"] = None if res.get("t_delivery") is None else (res["t_delivery"] - res["t_send"]) * 1000
                row["transactions"] = res.get("transactions")
                if res.get("rejected") and row["status"] == "missing":
                    row.update(status="corrupted", note=res["rejected"])
                if row["status"] in ("ok", "corrupted"):
                    self.answered.add(seq)
                counts[row["status"]] += 1
                if row["status"] == "ok" and recover_from is not None:
                    self._event("recovered", row["t_recv_abs"], seq, "first correct answer after the disconnect")
                    self.rows[-1]["recovery_s"] = row["t_recv_abs"] - recover_from
                    recover_from = None
                if res.get("error"):
                    # Unplanned: the link broke. Note it, reconnect, and time the recovery too.
                    row["note"] = (row["note"] + " " + res["error"]).strip()
                    t_int = now()
                    self._event("disconnect", None, seq, f"unplanned: {res['error']}")
                    self.rows[-1]["t_send_abs"] = t_int
                    try:
                        tr.reconnect(stop=self.stop)
                    except ConnectionError as e:
                        raise RunAborted(str(e))
                    recover_from = recover_from or t_int
                if self.progress:
                    rtt = (row["t_recv_abs"] - row["t_send_abs"]) * 1000 if row["status"] == "ok" else None
                    self.progress(seq + 1, counts, rtt)
                t_next = max(t_sched + period, now())
            tr.drain(min(deadline_s, 0.5), self.on_frame)  # late or duplicate answers still on the way
        return self._finish(deadline_s)

    def _finish(self, deadline_s):
        t0 = self.t0
        out = []
        for r in self.rows:
            rel = lambda k: None if r.get(k) is None else r[k] - t0  # noqa: E731
            row = {"seq": r.get("seq", ""), "t_sched_s": rel("t_sched_abs"), "t_send_s": rel("t_send_abs"),
                   "t_delivery_ms": r.get("t_delivery_ms"), "t_recv_s": rel("t_recv_abs"), "rtt_ms": None,
                   "status": r["status"], "fault": r.get("fault", ""), "nak_status": r.get("nak_status", ""),
                   "transactions": r.get("transactions"), "recovery_s": r.get("recovery_s"), "note": r.get("note", "")}
            if r["status"] in ("ok", "corrupted") and r.get("t_recv_abs") is not None:
                row["rtt_ms"] = (r["t_recv_abs"] - r["t_send_abs"]) * 1000
            if r["status"] in ("duplicate", "late", "out_of_order", "foreign", "bad_frame", "recovered"):
                row["t_send_s"] = None
            out.append(row)
        # RTT statistics use ok requests only; a corrupted request's time is kept in the row for reference.
        stat_rows = [dict(x, rtt_ms=x["rtt_ms"] if x["status"] == "ok" else None) for x in out]
        return out, summarize(stat_rows, self.spec.payload_len, deadline_s)
