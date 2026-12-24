"""Per-run summary from the per-message rows. Pure functions (unit-tested, no hardware).

Definitions (written into docs/benchmark.md too):
- A *request* row has status ok, corrupted or missing (exactly one row per seq).
    ok        = the correct echo of this seq arrived within the deadline
    corrupted = a NAK for this seq came back (the receiver found it damaged), or the response
                that came back was itself damaged (failed length / CRC / payload check)
    missing   = nothing usable within the deadline
- *Event* rows count extra things that arrived: duplicate (a 2nd copy of an answer already used),
  late (the answer of an earlier seq, after its deadline), out_of_order (an answer for a seq not
  sent yet), foreign (another run's test_id), bad_frame (damaged frame while nothing was waiting).
- RTT: t_recv - t_send of ok requests, both read on the gateway's perf_counter. ms.
- p95: linear interpolation between the two nearest ranks (same as numpy's default).
- std: sample standard deviation (n - 1).
- jitter: mean of |RTT(i) - RTT(i-1)| over consecutive ok requests, in send order.
- goodput: (number of ok requests x payload_len) / run duration, bytes/s. Only payload bytes of
  correct, unique answers: no header, CRC, framing, duplicates or retries.
- duration: from the first send to the end of the last request (its answer, or its deadline).
- achieved rate: (requests - 1) / (last send time - first send time), msg/s.
- success: ok / requests, %."""
import math
import statistics

REQUEST_STATUSES = ("ok", "corrupted", "missing")
EVENT_STATUSES = ("duplicate", "late", "out_of_order", "foreign", "bad_frame", "disconnect", "recovered")
ROW_FIELDS = ["seq", "t_sched_s", "t_send_s", "t_delivery_ms", "t_recv_s", "rtt_ms", "status", "fault",
              "nak_status", "transactions", "recovery_s", "note"]


def percentile(xs, p):
    if not xs:
        return None
    s = sorted(xs)
    k = (len(s) - 1) * p / 100.0
    f = math.floor(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def _r(x, nd=3):
    return None if x is None else round(x, nd)


def summarize(rows, payload_len, deadline_s):
    req = sorted((r for r in rows if r["status"] in REQUEST_STATUSES), key=lambda r: r["seq"])
    ev = [r for r in rows if r["status"] in EVENT_STATUSES]
    ok = [r for r in req if r["status"] == "ok"]
    rtts = [r["rtt_ms"] for r in ok]
    n = len(req)
    out = {"n_requests": n, "n_ok": len(ok),
           "n_corrupted": sum(r["status"] == "corrupted" for r in req),
           "n_missing": sum(r["status"] == "missing" for r in req)}
    for k in ("duplicate", "late", "out_of_order", "foreign", "bad_frame"):
        out["n_" + k] = sum(r["status"] == k for r in ev)
    out["n_out_of_order_or_late"] = out["n_late"] + out["n_out_of_order"] + out["n_foreign"]
    out["injected"] = sum(1 for r in req if r.get("fault") not in (None, "", "none"))
    out["success_pct"] = _r(100.0 * len(ok) / n if n else None, 2)

    if n:
        t_first = min(r["t_send_s"] for r in req)
        t_last_send = max(r["t_send_s"] for r in req)
        t_end = max((r["t_recv_s"] if r["t_recv_s"] is not None else r["t_send_s"] + deadline_s) for r in req)
        duration = t_end - t_first
    else:
        t_first = t_last_send = duration = 0.0
    out["duration_s"] = _r(duration)
    out["achieved_rate_msg_s"] = _r((n - 1) / (t_last_send - t_first) if n > 1 and t_last_send > t_first else None)
    late = [(r["t_send_s"] - r["t_sched_s"]) * 1000.0 for r in req if r.get("t_sched_s") is not None]
    out["send_late_p95_ms"] = _r(percentile(late, 95))
    out["send_late_max_ms"] = _r(max(late) if late else None)

    out["rtt_mean_ms"] = _r(statistics.fmean(rtts) if rtts else None)
    out["rtt_median_ms"] = _r(statistics.median(rtts) if rtts else None)
    out["rtt_p95_ms"] = _r(percentile(rtts, 95))
    out["rtt_std_ms"] = _r(statistics.stdev(rtts) if len(rtts) >= 2 else None)
    out["rtt_min_ms"] = _r(min(rtts) if rtts else None)
    out["rtt_max_ms"] = _r(max(rtts) if rtts else None)
    diffs = [abs(b - a) for a, b in zip(rtts, rtts[1:])]
    out["jitter_ms"] = _r(statistics.fmean(diffs) if diffs else None)
    unique_ok = len({r["seq"] for r in ok})
    out["goodput_B_s"] = _r(unique_ok * payload_len / duration if duration > 0 else None, 1)

    deliv = [r["t_delivery_ms"] for r in req if r.get("t_delivery_ms") is not None]
    out["delivery_mean_ms"] = _r(statistics.fmean(deliv) if deliv else None)
    tx = [r["transactions"] for r in req if r.get("transactions")]
    out["transactions_per_msg"] = _r(statistics.fmean(tx) if tx else None, 2)

    rec = [r["recovery_s"] for r in ev if r["status"] == "recovered" and r.get("recovery_s") is not None]
    out["n_disconnects"] = sum(r["status"] == "disconnect" for r in ev)
    out["n_recoveries"] = len(rec)
    out["recovery_mean_s"] = _r(statistics.fmean(rec) if rec else None, 4)
    out["recovery_max_s"] = _r(max(rec) if rec else None, 4)
    out["recovery_list_s"] = " ".join(f"{x:.4f}" for x in rec)
    return out
