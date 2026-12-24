"""Analysis of the benchmark CSVs for the Milestone 2 report: tables (numbers.json) and plots (PNG).

Reads only real results (never edits them):
  results/bench/main/                normal runs: 6 protocols x 3 sizes x 2 rates x 3 reps
  results/bench/faults/              controlled faults, repetition 1
  results/bench/faults_rep23/        controlled faults, repetitions 2 and 3 (if present)
  results/production_recovery.csv    production-mode physical fault tests
Writes:
  docs/report/figures/*.png          comparison plots (units on every axis)
  docs/report/figures/numbers.json   every number the report quotes

Run from the repo root:   python bench/analyze.py
Pooled statistics use every ok message of the 3 repetitions of a condition (3 x 500 = 1500 RTTs),
with the same definitions as gateway/s7gw/bench/stats.py (p95 = linear interpolation)."""
import csv
import io
import json
import os
import statistics
import sys
from collections import defaultdict

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "gateway"))
from s7gw.bench.stats import percentile  # noqa: E402  (same p95 as the harness)

BENCH = os.path.join(ROOT, "results", "bench")
OUT = os.path.join(ROOT, "docs", "report", "figures")

PROTOS = ["serial", "tcp", "udp", "mqtt_qos0", "mqtt_qos1", "modbus"]
WIFI = PROTOS[1:]
LABEL = {"serial": "USB serial (wired)", "tcp": "TCP", "udp": "UDP", "mqtt_qos0": "MQTT QoS 0",
         "mqtt_qos1": "MQTT QoS 1", "modbus": "Modbus TCP"}
# Colour follows the protocol in every figure (validated default categorical order, light mode).
COLOR = {"tcp": "#257de0", "udp": "#f47230", "mqtt_qos0": "#00b894", "mqtt_qos1": "#f2a600",
         "modbus": "#ee7fac", "serial": "#008a17"}
TWO_LINE = {"serial": "USB serial\n(wired)", "tcp": "TCP", "udp": "UDP", "mqtt_qos0": "MQTT\nQoS 0",
            "mqtt_qos1": "MQTT\nQoS 1", "modbus": "Modbus\nTCP"}
SIZES, RATES = [16, 64, 128], [10, 50]
FAULTS = ["omit", "duplicate", "corrupt", "disconnect"]
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"


# ---------------------------------------------------------------- reading
def read_summary(campaign):
    p = os.path.join(BENCH, campaign, "summary.csv")
    if not os.path.exists(p):
        return []
    with open(p, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def read_raw(campaign, run_key):
    """Request rows (ok/corrupted/missing) of one run, as dicts with floats."""
    p = os.path.join(BENCH, campaign, "runs", run_key + ".csv")
    with open(p, encoding="utf-8") as f:
        body = "\n".join(ln for ln in f.read().splitlines() if not ln.startswith("#"))
    rows = []
    for r in csv.DictReader(io.StringIO(body)):
        def num(k):
            return float(r[k]) if r.get(k) not in (None, "") else None
        rows.append({"seq": r["seq"], "status": r["status"], "rtt_ms": num("rtt_ms"), "t_send_s": num("t_send_s"),
                     "t_recv_s": num("t_recv_s"), "t_delivery_ms": num("t_delivery_ms"),
                     "recovery_s": num("recovery_s")})
    return rows


def f(x):
    return None if x in (None, "") else float(x)


def rng(xs):
    xs = [x for x in xs if x is not None]
    return [min(xs), max(xs)] if xs else None


def r3(x, nd=3):
    return None if x is None else round(x, nd)


# ---------------------------------------------------------------- numbers
def normal_numbers(main):
    cond = {}
    for p in PROTOS:
        for s in SIZES:
            for rt in RATES:
                runs = sorted([r for r in main if (r["protocol"], int(r["payload_len"]), int(r["rate_req_msg_s"]))
                               == (p, s, rt)], key=lambda r: int(r["rep"]))
                rtts, deliv, gaps_after_answer, write_after_answer = [], [], 0, 0
                n_ok = 0
                for r in runs:
                    rows = read_raw("main", r["run_key"])
                    ok = [x for x in rows if x["status"] == "ok"]
                    n_ok += len(ok)
                    rtts += [x["rtt_ms"] for x in ok]
                    deliv += [x["t_delivery_ms"] for x in rows if x["t_delivery_ms"] is not None]
                    write_after_answer += sum(1 for x in ok if x["t_delivery_ms"] is not None
                                              and x["t_delivery_ms"] > x["rtt_ms"])
                key = f"{p}|{s}|{rt}"
                cond[key] = {
                    "protocol": p, "payload_len": s, "rate_req": rt, "reps": len(runs),
                    "n_requests": sum(int(r["n_requests"]) for r in runs), "n_ok": n_ok,
                    "pooled_median_ms": r3(statistics.median(rtts)), "pooled_p95_ms": r3(percentile(rtts, 95)),
                    "pooled_mean_ms": r3(statistics.fmean(rtts)), "pooled_std_ms": r3(statistics.stdev(rtts)),
                    "pooled_max_ms": r3(max(rtts)),
                    "median_range_ms": rng([f(r["rtt_median_ms"]) for r in runs]),
                    "p95_range_ms": rng([f(r["rtt_p95_ms"]) for r in runs]),
                    "std_range_ms": rng([f(r["rtt_std_ms"]) for r in runs]),
                    "jitter_range_ms": rng([f(r["jitter_ms"]) for r in runs]),
                    "achieved_per_rep": [f(r["achieved_rate_msg_s"]) for r in runs],
                    "goodput_per_rep": [f(r["goodput_B_s"]) for r in runs],
                    "success_pct_per_rep": [f(r["success_pct"]) for r in runs],
                    "delivery_mean_ms": r3(statistics.fmean(deliv)) if deliv else None,
                    "tx_per_msg": rng([f(r["transactions_per_msg"]) for r in runs]),
                    "errors": {k: sum(int(r[k]) for r in runs) for k in
                               ("n_missing", "n_corrupted", "n_duplicate", "n_out_of_order_or_late", "n_bad_frame")},
                    "write_returned_after_answer": write_after_answer,
                    "per_run": [{"run_key": r["run_key"], "median": f(r["rtt_median_ms"]), "p95": f(r["rtt_p95_ms"]),
                                 "std": f(r["rtt_std_ms"]), "jitter": f(r["jitter_ms"]),
                                 "achieved": f(r["achieved_rate_msg_s"]), "goodput": f(r["goodput_B_s"])}
                                for r in runs],
                    "_rtts": rtts,
                }
    # per protocol, over all 18 runs (3 sizes x 2 rates x 3 reps)
    proto = {}
    for p in PROTOS:
        runs = [r for r in main if r["protocol"] == p]
        allr = [x for k, c in cond.items() if c["protocol"] == p for x in c["_rtts"]]
        proto[p] = {
            "runs": len(runs), "messages": sum(int(r["n_requests"]) for r in runs),
            "ok": sum(int(r["n_ok"]) for r in runs),
            "median_range_ms": rng([f(r["rtt_median_ms"]) for r in runs]),
            "p95_range_ms": rng([f(r["rtt_p95_ms"]) for r in runs]),
            "std_range_ms": rng([f(r["rtt_std_ms"]) for r in runs]),
            "jitter_range_ms": rng([f(r["jitter_ms"]) for r in runs]),
            "max_ms": max(f(r["rtt_max_ms"]) for r in runs),
            "pooled_median_ms": r3(statistics.median(allr)), "pooled_p95_ms": r3(percentile(allr, 95)),
            "achieved_at_50": rng([f(r["achieved_rate_msg_s"]) for r in runs if r["rate_req_msg_s"] == "50"]),
            "achieved_at_10": rng([f(r["achieved_rate_msg_s"]) for r in runs if r["rate_req_msg_s"] == "10"]),
            "goodput_at_50_128": rng([f(r["goodput_B_s"]) for r in runs
                                      if r["rate_req_msg_s"] == "50" and r["payload_len"] == "128"]),
            "tx_per_msg": rng([f(r["transactions_per_msg"]) for r in runs]),
            "delivery_mean_range_ms": rng([f(r["delivery_mean_ms"]) for r in runs]),
            "errors": {k: sum(int(r[k]) for r in runs) for k in
                       ("n_missing", "n_corrupted", "n_duplicate", "n_out_of_order_or_late", "n_bad_frame")},
        }
    meta = {
        "runs": len(main), "messages": sum(int(r["n_requests"]) for r in main),
        "ok": sum(int(r["n_ok"]) for r in main),
        "date_first": min(r["date_start"] for r in main), "date_last": max(r["date_end"] for r in main),
        "commits": sorted({f"gateway {r['gw_commit']}, A {r['fw_a']}, B {r['fw_b']}" for r in main}),
        "deadline_ms": sorted({r["deadline_ms"] for r in main}),
        "rssi_range_dbm": rng([f(r["b_rssi_dbm_start"]) for r in main] + [f(r["b_rssi_dbm_end"]) for r in main]),
        "send_late_p95_max_ms": max(f(r["send_late_p95_ms"]) for r in main),
        "over_requested_rate": [r["run_key"] for r in main
                                if f(r["achieved_rate_msg_s"]) > f(r["rate_req_msg_s"])],
    }
    return cond, proto, meta


def fault_numbers():
    rows = []
    for camp in ("faults", "faults_rep23"):
        for r in read_summary(camp):
            r["_campaign"] = camp
            rows.append(r)
    table = {}
    for p in PROTOS:
        for flt in FAULTS:
            runs = sorted([r for r in rows if r["protocol"] == p and r["fault"] == flt], key=lambda r: int(r["rep"]))
            rec = []
            for r in runs:
                rec += [float(x) for x in r["recovery_list_s"].split()] if r["recovery_list_s"] else []
            table[f"{p}|{flt}"] = {
                "protocol": p, "fault": flt, "reps": [int(r["rep"]) for r in runs],
                "campaigns": [r["_campaign"] for r in runs],
                "per_rep": [{k: int(r[k]) for k in ("injected", "n_ok", "n_missing", "n_corrupted", "n_duplicate",
                                                     "n_out_of_order_or_late", "n_recoveries", "n_requests")}
                            for r in runs],
                "recoveries_s": rec,
                "recovery_median_s": r3(statistics.median(rec), 4) if rec else None,
                "recovery_mean_s": r3(statistics.fmean(rec), 4) if rec else None,
                "recovery_max_s": r3(max(rec), 4) if rec else None,
                "rtt_median_range_ms": rng([f(r["rtt_median_ms"]) for r in runs]),
                "achieved_range": rng([f(r["achieved_rate_msg_s"]) for r in runs]),
            }
    meta = {
        "runs": len(rows),
        "per_campaign": {c: sum(1 for r in rows if r["_campaign"] == c) for c in ("faults", "faults_rep23")},
        "dates": [min(r["date_start"] for r in rows), max(r["date_end"] for r in rows)] if rows else None,
        "commits": sorted({f"gateway {r['gw_commit']}, A {r['fw_a']}, B {r['fw_b']}" for r in rows}),
        "plan": "64 B payload, 10 msg/s, 500 messages per run, a fault at seq 25, 75, 125, ... (10 per run)",
    }
    # does every run show exactly the expected tally?
    expected_ok = True
    for r in rows:
        inj, ok, miss, cor, dup = (int(r[k]) for k in ("injected", "n_ok", "n_missing", "n_corrupted", "n_duplicate"))
        n = int(r["n_requests"])
        exp = {"omit": (n - inj, inj, 0, 0), "corrupt": (n - inj, 0, inj, 0),
               "duplicate": (n, 0, 0, 0 if r["protocol"] == "modbus" else inj),
               "disconnect": (n, 0, 0, 0)}[r["fault"]]
        if (ok, miss, cor, dup) != exp or (r["fault"] == "disconnect" and int(r["n_recoveries"]) != inj):
            expected_ok = False
            meta.setdefault("unexpected", []).append(r["run_key"] + " (" + r["_campaign"] + ")")
    meta["all_as_expected"] = expected_ok
    return table, meta


def production_recovery():
    p = os.path.join(ROOT, "results", "production_recovery.csv")
    with open(p, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def evidence():
    """Counts from the saved test logs (production mode, duplicates, security), quoted in the report."""
    logs = os.path.join(ROOT, "results", "logs")

    def jload(name):
        with open(os.path.join(logs, name), encoding="utf-8") as fh:
            return json.load(fh)

    def jsonl(name):
        with open(os.path.join(logs, name), encoding="utf-8") as fh:
            return [json.loads(ln) for ln in fh if ln.strip()]

    out = {"checks": {}}
    for name in sorted(os.listdir(logs)):
        if name.endswith("_summary.json"):
            d = jload(name)
            checks = d.get("checks", [])
            out["checks"][name] = {"ok": d.get("ok"), "passed": sum(1 for c in checks if c["ok"]),
                                   "total": len(checks), "scenario": d.get("scenario", "b_dup_stale"),
                                   "fault_reason": d.get("fault_reason"),
                                   "recovery_batch_ok": d.get("recovery_batch_ok")}
    for name in ("run1_normal_gateway.jsonl", "run2_queuefull_gateway.jsonl"):
        rows = jsonl(name)
        out[name] = {"batch_complete": [r for r in rows if r.get("event") == "batch_complete"],
                     "queue_full_events": sum(1 for r in rows if r.get("event") == "queue_full"),
                     "faults": sum(1 for r in rows if r.get("event") == "fault")}
    t = jload("20261224_012756_mqtt_operator_test.json")
    out["mqtt_operator_test"] = {"passed": t["passed"], "total": t["total"],
                                 "steps": [[s["step"], s["pass"]] for s in t["steps"]]}
    v = jload("20261224_012747_server_verify.json")
    out["server_verify"] = {"all_ok": v["all_ok"], "batches": [
        {k: b.get(k) for k in ("batch", "target", "N", "K", "accepted_PASS", "rejected_FAIL", "duration_s")}
        for b in v["batches"]]}
    for name in ("20261224_012747_operator_cmds.jsonl", "20261224_061806_operator_cmds.jsonl"):
        c = defaultdict(int)
        for r in jsonl(name):
            c[f"{r.get('source')}|{r.get('status')}|{r.get('reason') or ''}"] += 1
        out[name] = dict(c)
    return out


def modbus_transactions():
    """How many Modbus transactions (writes + reads) each request needed, over all normal runs."""
    dist = defaultdict(int)
    for r in read_summary("main"):
        if r["protocol"] == "modbus":
            p = os.path.join(BENCH, "main", "runs", r["run_key"] + ".csv")
            with open(p, encoding="utf-8") as fh:
                body = "\n".join(ln for ln in fh.read().splitlines() if not ln.startswith("#"))
            for row in csv.DictReader(io.StringIO(body)):
                if row["status"] in ("ok", "corrupted", "missing"):
                    dist[row["transactions"]] += 1
    return dict(dist)


def serial_write_delay():
    """Serial 50 msg/s runs: how often the serial write() returned only after the answer was back."""
    out = {}
    for s in SIZES:
        n_ok = n_late = 0
        periods = []
        for rep in (1, 2, 3):
            rows = [x for x in read_raw("main", f"normal_serial_p{s}_r50_rep{rep}") if x["status"] == "ok"]
            n_ok += len(rows)
            n_late += sum(1 for x in rows if x["t_delivery_ms"] > x["rtt_ms"] + 20)
            rows.sort(key=lambda x: int(x["seq"]))
            periods += [(b["t_send_s"] - a["t_send_s"]) * 1000 for a, b in zip(rows, rows[1:])]
        slow = [x for x in periods if x > 40]
        out[str(s)] = {"messages": n_ok, "write_returned_20ms_after_answer": n_late,
                       "send_periods": len(periods), "periods_over_40ms": len(slow),
                       "slow_period_median_ms": r3(statistics.median(slow)) if slow else None}
    return out


# ---------------------------------------------------------------- plotting
def style(ax, ylabel, xlabel=None):
    ax.set_ylabel(ylabel, color=INK)
    if xlabel:
        ax.set_xlabel(xlabel, color=INK)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    for sp in ("left", "bottom"):
        ax.spines[sp].set_color("#999999")
    ax.tick_params(colors=INK2)


def save(fig, name):
    os.makedirs(OUT, exist_ok=True)
    fig.savefig(os.path.join(OUT, name), dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def grouped(ax, protos, groups, value, width=0.15, marker=None):
    """Bars: one group per x value, one bar per protocol (fixed colours). marker(p, g) adds a dot (p95)."""
    n = len(protos)
    for i, p in enumerate(protos):
        xs = [gi + (i - (n - 1) / 2) * width for gi in range(len(groups))]
        ys = [value(p, g) for g in groups]
        ax.bar(xs, ys, width * 0.86, color=COLOR[p], label=LABEL[p], zorder=2)
        if marker:
            ax.scatter(xs, [marker(p, g) for g in groups], s=22, color=INK, marker="_", linewidths=1.6, zorder=3)
    ax.set_xticks(range(len(groups)))


def plots(cond, proto, faults, swd):
    plt.rcParams.update({"font.size": 9, "font.family": "DejaVu Sans"})

    # 1. RTT median (bar) and p95 (tick) per payload, Wi-Fi protocols, one panel per rate
    fig, axes = plt.subplots(1, 2, figsize=(9.2, 3.6), sharey=True)
    for ax, rt in zip(axes, RATES):
        grouped(ax, WIFI, SIZES, lambda p, s: cond[f"{p}|{s}|{rt}"]["pooled_median_ms"],
                marker=lambda p, s: cond[f"{p}|{s}|{rt}"]["pooled_p95_ms"])
        ax.set_xticklabels([f"{s} B" for s in SIZES])
        ax.set_title(f"requested {rt} msg/s", color=INK, fontsize=9)
        style(ax, "RTT (ms)" if rt == 10 else "", "payload size")
    axes[0].scatter([], [], marker="_", color=INK, s=40, linewidths=1.6, label="95th percentile")
    h, lab = axes[0].get_legend_handles_labels()
    fig.legend(h, lab, frameon=False, fontsize=8, ncol=6, loc="lower center", bbox_to_anchor=(0.5, -0.11))
    fig.suptitle("Wi-Fi protocols: RTT median (bar) and 95th percentile (black tick), 1500 messages per bar",
                 fontsize=9.5, color=INK)
    save(fig, "fig_rtt_wifi.png")

    # 2. USB serial (wired, separate link): median and p95 vs payload
    fig, ax = plt.subplots(figsize=(4.6, 3.2))
    grouped(ax, ["serial"], SIZES, lambda p, s: cond[f"serial|{s}|10"]["pooled_median_ms"], width=0.35,
            marker=lambda p, s: cond[f"serial|{s}|10"]["pooled_p95_ms"])
    ax.set_xticklabels([f"{s} B" for s in SIZES])
    for gi, s in enumerate(SIZES):
        ax.text(gi, cond[f"serial|{s}|10"]["pooled_p95_ms"] + 0.6, f"{cond[f'serial|{s}|10']['pooled_median_ms']:.1f}",
                ha="center", fontsize=8, color=INK)
    style(ax, "RTT (ms)", "payload size")
    ax.set_title("USB serial, 115200 baud (wired), 10 msg/s:\nmedian (bar, value) and p95 (tick)", fontsize=9, color=INK)
    save(fig, "fig_rtt_serial.png")

    # 3. RTT distribution (CDF), 64 B at 10 msg/s, pooled 3 reps
    fig, ax = plt.subplots(figsize=(6.4, 3.6))
    for p in WIFI:
        xs = sorted(cond[f"{p}|64|10"]["_rtts"])
        ys = [(i + 1) / len(xs) * 100 for i in range(len(xs))]
        ax.plot(xs, ys, color=COLOR[p], linewidth=2, label=LABEL[p])
    ax.set_xlim(0, 80)
    ax.axhline(95, color="#999999", linewidth=0.8, linestyle=":")
    ax.text(79, 93, "95 %", ha="right", va="top", fontsize=8, color=INK2)
    style(ax, "share of messages with RTT \u2264 x (%)", "RTT (ms)")
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.legend(frameon=False, fontsize=8, loc="lower right")
    ax.set_title("RTT distribution, 64 B payload, 10 msg/s (1500 messages per protocol; x axis cut at 80 ms)",
                 fontsize=9, color=INK)
    save(fig, "fig_rtt_cdf.png")

    # 4. Achieved vs requested rate at 50 msg/s (dots = the 3 repetitions)
    fig, ax = plt.subplots(figsize=(9.2, 3.4))
    n = len(PROTOS)
    for i, p in enumerate(PROTOS):
        for gi, s in enumerate(SIZES):
            x = gi + (i - (n - 1) / 2) * 0.13
            vals = cond[f"{p}|{s}|50"]["achieved_per_rep"]
            ax.bar(x, statistics.fmean(vals), 0.11, color=COLOR[p], label=LABEL[p] if gi == 0 else None, zorder=2)
            ax.scatter([x] * len(vals), vals, s=7, color=INK, zorder=3)
    ax.axhline(50, color=INK2, linewidth=1, linestyle="--")
    ax.text(2.55, 50.5, "requested 50 msg/s", ha="right", va="bottom", fontsize=8, color=INK2)
    ax.set_xticks(range(len(SIZES)))
    ax.set_xticklabels([f"{s} B" for s in SIZES])
    ax.set_ylim(0, 58)
    style(ax, "achieved rate (msg/s)", "payload size")
    ax.legend(frameon=False, fontsize=8, ncol=6, loc="lower center", bbox_to_anchor=(0.5, -0.38))
    ax.set_title("Achieved send rate at a requested 50 msg/s (bar = mean of 3 repetitions, dots = each repetition)",
                 fontsize=9, color=INK)
    save(fig, "fig_achieved_rate.png")

    # 5. Goodput at 50 msg/s
    fig, ax = plt.subplots(figsize=(9.2, 3.4))
    grouped(ax, PROTOS, SIZES, lambda p, s: statistics.fmean(cond[f"{p}|{s}|50"]["goodput_per_rep"]), width=0.13)
    ax.set_xticklabels([f"{s} B" for s in SIZES])
    style(ax, "goodput (payload bytes/s)", "payload size")
    ax.legend(frameon=False, fontsize=8, ncol=6, loc="lower center", bbox_to_anchor=(0.5, -0.38))
    ax.set_title("Goodput at a requested 50 msg/s: correct, unique payload bytes per second (mean of 3 repetitions)",
                 fontsize=9, color=INK)
    save(fig, "fig_goodput.png")

    # 6. Variability: std and jitter per run (18 runs per protocol), dots + median line
    fig, axes = plt.subplots(1, 2, figsize=(9.2, 3.3), sharey=True)
    for ax, (k, title) in zip(axes, (("std", "RTT standard deviation per run"), ("jitter", "RTT jitter per run"))):
        for i, p in enumerate(PROTOS):
            vals = [r[k] for c in cond.values() if c["protocol"] == p for r in c["per_run"]]
            ax.scatter([i] * len(vals), vals, s=10, color=COLOR[p], alpha=0.9, zorder=3)
            ax.plot([i - 0.25, i + 0.25], [statistics.median(vals)] * 2, color=INK, linewidth=1.6, zorder=4)
        ax.set_xticks(range(len(PROTOS)))
        ax.set_xticklabels([TWO_LINE[p] for p in PROTOS], fontsize=7.5)
        ax.set_title(title + " (dots = 18 runs, line = median)", fontsize=9, color=INK)
        style(ax, "ms" if k == "std" else "")
    save(fig, "fig_variability.png")

    # 7. Recovery time after a controlled disconnect (all repetitions), log scale
    fig, ax = plt.subplots(figsize=(6.4, 3.4))
    for i, p in enumerate(PROTOS):
        rec = faults[f"{p}|disconnect"]["recoveries_s"]
        ax.scatter([i] * len(rec), [x * 1000 for x in rec], s=10, color=COLOR[p], zorder=3)
        if rec:
            ax.plot([i - 0.25, i + 0.25], [statistics.median(rec) * 1000] * 2, color=INK, linewidth=1.6, zorder=4)
    ax.set_yscale("log")
    ax.set_xticks(range(len(PROTOS)))
    ax.set_xticklabels([TWO_LINE[p] for p in PROTOS], fontsize=7.5)
    style(ax, "recovery time (ms, log scale)")
    nrep = max(len(faults[f"{p}|disconnect"]["reps"]) for p in PROTOS)
    ax.set_title(f"Recovery time: gateway closes the link, then first correct answer\n"
                 f"(dots = every disconnect, {nrep} repetition(s) x 10; line = median)", fontsize=9, color=INK)
    save(fig, "fig_recovery.png")

    # 8. Serial: write() return time vs RTT, 64 B at 50 msg/s (why the achieved rate is lower)
    fig, ax = plt.subplots(figsize=(6.4, 3.3))
    d, rt = [], []
    for rep in (1, 2, 3):
        for x in read_raw("main", f"normal_serial_p64_r50_rep{rep}"):
            if x["status"] == "ok":
                d.append(x["t_delivery_ms"])
                rt.append(x["rtt_ms"])
    bins = [i for i in range(0, 72, 2)]
    ax.hist(rt, bins=bins, color=COLOR["serial"], label="RTT (answer arrived)", zorder=2)
    ax.hist(d, bins=bins, color="#6a4ce2", alpha=0.75, label="serial write() returned", zorder=3)
    style(ax, "messages (count)", "time after the send started (ms)")
    ax.legend(frameon=False, fontsize=8)
    ax.set_title("USB serial, 64 B, 50 msg/s, 3 repetitions (1500 messages):\n"
                 "the answer is back after ~16 ms, but write() sometimes returns only after ~57 ms",
                 fontsize=9, color=INK)
    save(fig, "fig_serial_write.png")


def main():
    main_rows = read_summary("main")
    cond, proto, meta = normal_numbers(main_rows)
    faults, fmeta = fault_numbers()
    swd = serial_write_delay()
    plots(cond, proto, faults, swd)
    for c in cond.values():
        del c["_rtts"]
    out = {"normal": {"meta": meta, "per_protocol": proto, "per_condition": cond},
           "faults": {"meta": fmeta, "table": faults},
           "serial_write_delay": swd,
           "evidence": evidence(),
           "modbus_tx_per_request": modbus_transactions(),
           "production_recovery": production_recovery()}
    with open(os.path.join(OUT, "numbers.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
    print(f"wrote {len(os.listdir(OUT))} files to {os.path.relpath(OUT, ROOT)}; "
          f"normal runs {meta['runs']}, fault runs {fmeta['runs']} {fmeta['per_campaign']}, "
          f"faults as expected: {fmeta['all_as_expected']}")


if __name__ == "__main__":
    main()
