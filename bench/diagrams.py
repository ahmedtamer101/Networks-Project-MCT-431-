"""Architecture, state and sequence diagrams for the report (drawn with matplotlib, no extra tools).

Run from the repo root:   python bench/diagrams.py
Writes docs/report/figures/diag_*.png. The content follows the code:
  gateway states   gateway/s7gw/core.py (start_batch, pause, resume, stop, fault, on_result)
  station A states firmware/station_a/src/main.cpp (handleCommand, handleAck, productionTick)
  station B        firmware/station_b/src/main.cpp (handleSetRule, handleJob, inspectionTick)
  job sequence     docs/messages.md sections 5-8"""
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "report", "figures")
INK, INK2 = "#191919", "#555555"
BLUE, BLUE_BG = "#257de0", "#e8f1fc"
GREEN, GREEN_BG = "#008a17", "#e6f4e8"
GREY_BG = "#f3f3f3"
RED, RED_BG = "#c62828", "#fdecec"


def canvas(w, h):
    fig, ax = plt.subplots(figsize=(w, h))
    ax.set_xlim(0, w * 10)
    ax.set_ylim(0, h * 10)
    ax.axis("off")
    plt.rcParams.update({"font.family": "DejaVu Sans"})
    return fig, ax


def box(ax, x, y, w, h, title, lines=(), edge=BLUE, face=BLUE_BG, size=9, round_=1.2):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={round_}",
                                linewidth=1.4, edgecolor=edge, facecolor=face, zorder=2))
    if lines:
        ax.text(x + w / 2, y + h - 2.2, title, ha="center", va="top", fontsize=size, weight="bold", color=INK, zorder=3)
        ax.text(x + w / 2, y + h - 5.6, "\n".join(lines), ha="center", va="top", fontsize=size - 1.5,
                color=INK, linespacing=1.35, zorder=3)
    else:
        ax.text(x + w / 2, y + h / 2, title, ha="center", va="center", fontsize=size, weight="bold", color=INK, zorder=3)


def arrow(ax, p, q, text="", both=False, color=INK, rad=0.0, style="-", tx=0, ty=0, size=7.5, ha="center",
          lw=1.3):
    a = FancyArrowPatch(p, q, arrowstyle="<|-|>" if both else "-|>", mutation_scale=11, linewidth=lw,
                        color=color, linestyle=style, connectionstyle=f"arc3,rad={rad}", zorder=4,
                        shrinkA=2, shrinkB=2)
    ax.add_patch(a)
    if text:
        mx, my = (p[0] + q[0]) / 2 + tx, (p[1] + q[1]) / 2 + ty
        ax.text(mx, my, text, ha=ha, va="center", fontsize=size, color=INK, zorder=5,
                bbox=dict(boxstyle="round,pad=0.25", facecolor="white", edgecolor="none", alpha=0.95))


def save(fig, name):
    os.makedirs(OUT, exist_ok=True)
    fig.savefig(os.path.join(OUT, name), dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def architecture():
    fig, ax = canvas(10, 6.4)
    # gateway PC (centre)
    ax.add_patch(FancyBboxPatch((34, 6), 32, 52, boxstyle="round,pad=0,rounding_size=1.5", linewidth=1.6,
                                edgecolor=INK2, facecolor=GREY_BG, zorder=1))
    ax.text(50, 57, "Gateway PC (Windows 11)\nWi-Fi hotspot 192.168.137.1", ha="center", va="top",
            fontsize=7.6, weight="bold", color=INK)
    box(ax, 36, 27, 28, 24, "Python gateway (asyncio)",
        ["core: Idle / Running / Paused / Fault", "inspection queue (capacity 16)",
         "ids, acks, retries, duplicate + stale", "heartbeats (3 s timeout)",
         "benchmark harness (6 transports)", "HTTP + WebSocket :8080", "MQTT operator interface"], size=8.2)
    box(ax, 36, 8, 28, 16, "Mosquitto 2.1.4 :1883",
        ["users + passwords, ACL", "allow_anonymous false", "set_tcp_nodelay true"], edge=INK2, face="white",
        size=8.2)
    # devices
    box(ax, 1, 34, 23, 16, "ESP32 A", ["production station", "a part every cycle_ms", "COM6 (CP210x)",
                                         "benchmark echo"], edge=GREEN, face=GREEN_BG)
    box(ax, 76, 28, 23, 22, "ESP32 B", ["inspection station", "verdict computed", "HERE only:",
                                          "(part_id + K) mod N", "== 0 -> FAIL"], edge=BLUE, face=BLUE_BG)
    box(ax, 1, 6, 23, 15, "Operator PC", ["browser", "MQTT client", "(this PC or a laptop", "on the hotspot)"],
        edge=INK2, face="white")
    # A <-> gateway: wired
    arrow(ax, (24, 42), (36, 42), both=True, color=GREEN, lw=2.2)
    ax.text(30, 44, "USB cable\n(WIRED)\nSLIP, 115200", ha="center", va="bottom", fontsize=6.6, color=GREEN,
            weight="bold")
    # B <-> gateway: Wi-Fi
    arrow(ax, (64, 46), (76, 46), both=True, color=BLUE, lw=2.2)
    ax.text(70, 48, "Wi-Fi\nTCP :5000\nproduction", ha="center", va="bottom", fontsize=6.6, color=BLUE,
            weight="bold")
    arrow(ax, (64, 38), (76, 38), both=True, color=BLUE, style="--")
    ax.text(70, 36.5, "benchmark:\nTCP :5001\nUDP :5002\nModbus :502", ha="center", va="top", fontsize=6.3,
            color=INK2)
    arrow(ax, (64, 18), (78, 28), both=True, color=BLUE, style="--")
    ax.text(73.5, 16.5, "MQTT\nbenchmark\n(via broker)", ha="center", va="top", fontsize=6.3, color=INK2)
    # operator <-> gateway
    arrow(ax, (36, 30), (24, 18), both=True, color=INK2)
    ax.text(29, 27.5, "HTTP +\nWebSocket", ha="center", va="center", fontsize=6.3, color=INK2)
    arrow(ax, (36, 12), (24, 10), both=True, color=INK2)
    ax.text(30, 7.6, "MQTT", ha="center", va="center", fontsize=6.3, color=INK2)
    ax.text(50, 2.2, "A and B never talk directly: a part goes A -> gateway queue -> B, and B's verdict goes back "
            "to the gateway (the PDF allows 'via gateway').", ha="center", va="center", fontsize=7.2, color=RED)
    save(fig, "diag_architecture.png")


def state_gateway():
    fig, ax = canvas(9, 6.0)
    pos = {"Idle": (4, 22), "Running": (38, 34), "Paused": (72, 34), "Fault": (38, 4)}
    for name, (x, y) in pos.items():
        red = name == "Fault"
        box(ax, x, y, 16, 9, name, edge=RED if red else BLUE, face=RED_BG if red else BLUE_BG, size=10)
    arrow(ax, (20, 29), (38, 39.5), rad=-0.2)
    ax.text(26, 43, "start(target, cycle_ms, inspect_ms, N, K)\nA and B healthy; N, K sent to B first",
            ha="center", va="center", fontsize=6.8, color=INK, zorder=6,
            bbox=dict(boxstyle="round,pad=0.3", facecolor="white", edgecolor="none"))
    arrow(ax, (38, 35), (20, 25))
    ax.text(21, 23, "batch complete (all parts\nproduced AND inspected,\nfinal counts) or stop",
            ha="left", va="top", fontsize=6.6, color=INK)
    arrow(ax, (54, 40.5), (72, 40.5))
    ax.text(63, 42, "pause", ha="center", va="bottom", fontsize=7.2, color=INK)
    arrow(ax, (72, 36.5), (54, 36.5))
    ax.text(63, 35, "resume", ha="center", va="top", fontsize=7.2, color=INK)
    arrow(ax, (80, 43), (6, 31), rad=0.45)
    ax.text(43, 56.5, "stop", ha="center", va="center", fontsize=7.2, color=INK)
    arrow(ax, (46, 34), (46, 13))
    arrow(ax, (80, 34), (54, 11), rad=0.12)
    ax.text(75, 16, "any problem -> Fault:\nno heartbeat for 3 s or link lost,\nreboot, no ack after 4 sends,\n"
            "no result in inspect_ms + 5 s,\nwrong rule or part in a result,\nA reports Fault", ha="center",
            va="center", fontsize=6.4, color=RED,
            bbox=dict(boxstyle="round,pad=0.35", facecolor="white", edgecolor=RED, lw=0.8))
    arrow(ax, (38, 7), (10, 22), rad=-0.3)
    ax.text(13, 8.5, "stop (the operator\nacknowledges the fault)", ha="center", va="center", fontsize=6.6,
            color=INK)
    save(fig, "diag_state_gateway.png")


def state_stations():
    fig, ax = canvas(10, 4.6)
    ax.text(25, 44, "Station A (production)", ha="center", fontsize=9, weight="bold", color=GREEN)
    pa = {"Idle": (0, 18), "Running": (19, 31), "Paused": (37, 20), "Fault": (19, 3)}
    for n, (x, y) in pa.items():
        box(ax, x, y, 12, 7, n, edge=RED if n == "Fault" else GREEN, face=RED_BG if n == "Fault" else GREEN_BG)
    arrow(ax, (6, 25), (19, 35), rad=-0.3)
    ax.text(5, 33, "start", ha="center", fontsize=7, color=INK)
    arrow(ax, (20, 31), (12, 23))
    ax.text(17.5, 25.6, "done /\nstop", ha="left", va="top", fontsize=6.6, color=INK)
    arrow(ax, (31, 36), (43, 27), rad=-0.3)
    ax.text(43, 33, "pause", ha="center", fontsize=7, color=INK)
    arrow(ax, (38, 27), (31, 32))
    ax.text(32.5, 26.5, "resume", ha="center", va="top", fontsize=6.6, color=INK)
    arrow(ax, (25, 31), (25, 10))
    ax.text(26, 17.5, "no ack after\n4 sends, or part\nrefused (not\nqueue_full)", ha="left", va="center",
            fontsize=6.2, color=RED)
    arrow(ax, (19, 6), (6, 18), rad=-0.25)
    ax.text(7.5, 8.5, "stop", ha="center", fontsize=7, color=INK)
    ax.text(25, 0, "done = all parts accepted by the gateway. queue_full: A keeps the SAME part,\n"
            "waits 200 ms and asks again (block production). Paused or stopped: no new part.",
            ha="center", va="top", fontsize=6.2, color=INK2)
    ax.plot([52, 52], [0, 46], color="#cccccc", linewidth=1)
    ax.text(76, 44, "Station B (inspection)", ha="center", fontsize=9, weight="bold", color=BLUE)
    for n, x in (("No rule", 54), ("Ready", 71), ("Inspecting", 88)):
        box(ax, x, 24, 11, 7, n, size=8.2)
    arrow(ax, (65, 27.5), (71, 27.5))
    ax.text(68, 33, "set_rule\n-> ack, done", ha="center", va="bottom", fontsize=6.3, color=INK)
    arrow(ax, (82, 29), (88, 29))
    ax.text(85, 33, "job\n-> ack", ha="center", va="bottom", fontsize=6.3, color=INK)
    arrow(ax, (88, 26), (82, 26))
    ax.text(85, 22.5, "after inspect_ms:\nverdict -> result", ha="center", va="top", fontsize=6.3, color=INK)
    ax.text(76.5, 14, "job with no rule -> rejected 'no_rule'; job while inspecting -> 'busy'\n"
            "same job_id again -> ack dup:true + stored result, never inspected twice\n"
            "same cmd_id again -> ack dup:true + done, rule NOT changed again\n"
            "the gateway sends a new set_rule (N, K) at every batch start",
            ha="center", va="top", fontsize=6.2, color=INK2, linespacing=1.5)
    save(fig, "diag_state_stations.png")


def sequence_job():
    fig, ax = canvas(9, 6.2)
    xs = {"Station A": 10, "Gateway": 45, "Station B": 80}
    for n, x in xs.items():
        box(ax, x - 9, 55, 18, 5.5, n, size=9, edge=GREEN if n == "Station A" else BLUE,
            face=GREEN_BG if n == "Station A" else BLUE_BG)
        ax.plot([x, x], [14, 55], color="#bbbbbb", linewidth=1, linestyle="--", zorder=1)

    def msg(y, a, b, text, color=INK):
        arrow(ax, (xs[a], y), (xs[b], y), color=color)
        ax.text((xs[a] + xs[b]) / 2, y + 1.3, text, ha="center", va="bottom", fontsize=6.8, color=color)

    def note(y, text):
        ax.text(47, y, text, ha="left", va="center", fontsize=6.6, color=BLUE, weight="bold")

    msg(51, "Station A", "Gateway", "part {job_id 41, part_id 41}  (SLIP over USB)")
    msg(46, "Gateway", "Station A", "ack accepted (or rejected queue_full: A holds the part)", color=INK2)
    msg(40, "Gateway", "Station B", "job {job_id 41, part_id 41}  (TCP :5000)")
    note(37.5, "(1) DELIVERY: bytes handed to TCP")
    msg(33, "Station B", "Gateway", "ack {job_id 41, accepted}")
    note(30.5, "(2) ACCEPTANCE: B parsed + validated")
    ax.add_patch(FancyBboxPatch((xs["Station B"] - 1.2, 21), 2.4, 11, boxstyle="round,pad=0,rounding_size=0.5",
                                facecolor=BLUE_BG, edgecolor=BLUE, zorder=3))
    ax.text(xs["Station B"] + 2.5, 26.5, "wait inspect_ms;\nFAIL if\n(41 + K) mod N == 0,\nelse PASS",
            fontsize=6.3, color=INK, va="center")
    msg(19, "Station B", "Gateway", "result {job_id 41, part_id 41, verdict, N, K}")
    note(16.5, "(3) COMPLETION: verdict for the SAME job_id")
    ax.text(2, 11, "Each event is logged separately with its own time. Delivery is never taken as completion.\n"
                   "No ack within 1 s: the SAME job (same job_id) is sent again, at most 4 sends, then Fault.\n"
                   "B gets job 41 again: ack dup:true (+ the stored result), so it is executed at most once.\n"
                   "A result counts only if job 41 is still outstanding and not older than the maximum age;\n"
                   "otherwise it is logged as stale or duplicate and dropped. No result in inspect_ms + 5 s: Fault.",
            ha="left", va="top", fontsize=6.6, color=INK2, linespacing=1.5)
    save(fig, "diag_sequence_job.png")


if __name__ == "__main__":
    architecture()
    state_gateway()
    state_stations()
    sequence_job()
    print("wrote diag_architecture.png, diag_state_gateway.png, diag_state_stations.png, diag_sequence_job.png")
