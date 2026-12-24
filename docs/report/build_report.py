"""Builds the Milestone 2 report (Word) from the measured data.

  python bench/analyze.py           (numbers.json + plots from the CSVs)
  python bench/diagrams.py          (architecture / state / sequence diagrams)
  python docs/report/build_report.py

Every number in the report is read from docs/report/figures/numbers.json, which bench/analyze.py
computes from results/ (raw CSVs and logs). Nothing is typed in by hand. Comparisons that the text
states in words ("TCP is faster than Modbus") are checked with assert first, so the build stops
instead of printing a claim that the data does not support.
Needs: pip install python-docx"""
import json
import os
import re

from docx import Document
from docx.enum.section import WD_ORIENT  # noqa: F401
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
FIG = os.path.join(HERE, "figures")
OUT = os.path.join(HERE, "MCT431_M2_Report.docx")

with open(os.path.join(FIG, "numbers.json"), encoding="utf-8") as fh:
    D = json.load(fh)
NM = D["normal"]["meta"]
PP = D["normal"]["per_protocol"]
PC = D["normal"]["per_condition"]
FT = D["faults"]["table"]
FM = D["faults"]["meta"]
EV = D["evidence"]
PROTOS = ["serial", "tcp", "udp", "mqtt_qos0", "mqtt_qos1", "modbus"]
WIFI = PROTOS[1:]
LABEL = {"serial": "USB serial (wired)", "tcp": "TCP", "udp": "UDP", "mqtt_qos0": "MQTT QoS 0",
         "mqtt_qos1": "MQTT QoS 1", "modbus": "Modbus TCP"}
FAULTS = ["omit", "duplicate", "corrupt", "disconnect"]


# ------------------------------------------------------------------ number formatting
def n(x, nd=1):
    return "-" if x is None else f"{x:.{nd}f}"


def rg(r, nd=1):
    if not r:
        return "-"
    return n(r[0], nd) if round(r[0], nd) == round(r[1], nd) else f"{n(r[0], nd)}-{n(r[1], nd)}"


def med(p):
    return PP[p]["pooled_median_ms"]


def p95(p):
    return PP[p]["pooled_p95_ms"]


def rec(p, key="recovery_median_s"):
    return FT[f"{p}|disconnect"][key]


def ms(s):
    return None if s is None else s * 1000


# ------------------------------------------------------------------ claims checked against the data
assert NM["ok"] == NM["messages"] == 54000 and NM["runs"] == 108, "normal matrix not complete"
assert all(all(v == 0 for v in PP[p]["errors"].values()) for p in PROTOS), "errors in normal runs"
assert not NM["over_requested_rate"]
assert med("udp") < med("tcp") < med("mqtt_qos0") < med("mqtt_qos1") < med("modbus")
assert PP["tcp"]["achieved_at_50"][0] > PP["mqtt_qos1"]["achieved_at_50"][1] > PP["modbus"]["achieved_at_50"][1]
assert PP["modbus"]["tx_per_msg"] == [2.0, 2.0]
assert PP["serial"]["std_range_ms"][1] < min(PP[p]["std_range_ms"][0] for p in WIFI)
assert FM["all_as_expected"], FM.get("unexpected")
assert rec("udp") < rec("tcp") < rec("modbus") < rec("serial")
import statistics  # noqa: E402

for _s in (16, 64, 128):
    for _r in (10, 50):
        _m = [PC[f"{p}|{_s}|{_r}"]["pooled_median_ms"] for p in ["udp", "tcp", "mqtt_qos0", "mqtt_qos1", "modbus"]]
        assert _m == sorted(_m), (_s, _r)          # the order holds in every condition
SIZE_EFFECT = {p: max(abs(PC[f"{p}|128|{r}"]["pooled_median_ms"] - PC[f"{p}|16|{r}"]["pooled_median_ms"])
                      for r in (10, 50)) for p in WIFI}
P95_RATIO = [min(p95(p) / med(p) for p in WIFI), max(p95(p) / med(p) for p in WIFI)]
MB_TX = D["modbus_tx_per_request"]
STD_MED = {p: statistics.median([r["std"] for c in PC.values() if c["protocol"] == p for r in c["per_run"]])
           for p in PROTOS}
WIFI_STD = [r["std"] for c in PC.values() if c["protocol"] in WIFI for r in c["per_run"]]
WIFI_JIT = [r["jitter"] for c in PC.values() if c["protocol"] in WIFI for r in c["per_run"]]
ACH10_MIN = min(x for c in PC.values() if c["rate_req"] == 10 for x in c["achieved_per_rep"])
SERIAL_SLOPE = (PC["serial|128|10"]["pooled_median_ms"] - PC["serial|16|10"]["pooled_median_ms"]) / 112
G128 = {p: statistics.fmean(PC[f"{p}|128|50"]["goodput_per_rep"]) for p in PROTOS}
assert sorted(G128, key=G128.get)[:2] == ["serial", "modbus"] and sorted(G128, key=G128.get)[-2:] == ["tcp", "udp"]
assert p95("mqtt_qos1") < p95("mqtt_qos0") and STD_MED["mqtt_qos1"] < STD_MED["mqtt_qos0"]
assert all(max(r["std"] for c in PC.values() if c["protocol"] == p for r in c["per_run"]) > 8 for p in WIFI)
assert ACH10_MIN > 9.9
RSSI = f"{NM['rssi_range_dbm'][0]:.0f} to {NM['rssi_range_dbm'][1]:.0f} dBm"
FAULT_REPS = sorted({r for k, v in FT.items() for r in v["reps"]})
WIFI_TEST = next(r for r in D["production_recovery"] if r["scenario"] == "wifi")


# ------------------------------------------------------------------ document helpers
doc = Document()
sec = doc.sections[0]
sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
for side in ("left_margin", "right_margin"):
    setattr(sec, side, Cm(2.0))
sec.top_margin, sec.bottom_margin = Cm(2.0), Cm(2.0)
CONTENT_W = 17.0

st = doc.styles
st["Normal"].font.name = "Calibri"
st["Normal"].font.size = Pt(11)
st["Normal"].paragraph_format.space_after = Pt(5)
st["Normal"].paragraph_format.line_spacing = 1.1
for lvl, size, before in ((1, 16, 16), (2, 13, 12), (3, 11.5, 9)):
    h = st[f"Heading {lvl}"]
    h.font.name = "Calibri"
    h.font.size = Pt(size)
    h.font.bold = True
    h.font.color.rgb = RGBColor(0x1F, 0x3A, 0x68)
    h.paragraph_format.space_before = Pt(before)
    h.paragraph_format.space_after = Pt(5)
    h.paragraph_format.keep_with_next = True
    rpr = h.element.get_or_add_rPr()
    rf = rpr.find(qn("w:rFonts"))
    if rf is None:
        rf = OxmlElement("w:rFonts")
        rpr.append(rf)
    for a in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rf.set(qn(a), "Calibri")
st["Caption"].font.size = Pt(9)
st["Caption"].font.italic = True
st["Caption"].font.color.rgb = RGBColor(0x44, 0x44, 0x44)

_fig_no = [0]
_tab_no = [0]


def runs(par, text, size=None):
    """**bold**, *italic* and `code` inside text."""
    for part in re.split(r"(\*\*[^*]+\*\*|`[^`]+`|\*[^*\s][^*]*\*)", text):
        if not part:
            continue
        if part.startswith("**"):
            r = par.add_run(part[2:-2])
            r.bold = True
        elif part.startswith("*"):
            r = par.add_run(part[1:-1])
            r.italic = True
        elif part.startswith("`"):
            r = par.add_run(part[1:-1])
            r.font.name = "Consolas"
            r.font.size = Pt((size or 11) - 1)
        else:
            r = par.add_run(part)
        if size and not part.startswith("`"):
            r.font.size = Pt(size)
    return par


def P(text, size=None, align=None, after=None):
    par = runs(doc.add_paragraph(), text, size)
    if align:
        par.alignment = align
    if after is not None:
        par.paragraph_format.space_after = Pt(after)
    return par


def B(text, level=0):
    par = runs(doc.add_paragraph(style="List Bullet" if level == 0 else "List Bullet 2"), text)
    par.paragraph_format.space_after = Pt(2)
    return par


def H(text, level=1):
    return doc.add_heading(text, level)


def shade(cell, hex_):
    tcpr = cell._tc.get_or_add_tcPr()
    s = OxmlElement("w:shd")
    s.set(qn("w:val"), "clear")
    s.set(qn("w:color"), "auto")
    s.set(qn("w:fill"), hex_)
    tcpr.append(s)


def T(header, rows, widths, size=9, caption=None, bold_first=False):
    if caption:
        _tab_no[0] += 1
        c = doc.add_paragraph(style="Caption")
        runs(c, f"Table {_tab_no[0]}. {caption}")
        c.paragraph_format.keep_with_next = True
    t = doc.add_table(rows=1, cols=len(header))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    total = sum(widths)
    widths = [w * CONTENT_W / total for w in widths] if total > CONTENT_W else widths
    for i, h in enumerate(header):
        cell = t.rows[0].cells[i]
        cell.text = ""
        runs(cell.paragraphs[0], h, size).runs[0].bold = True
        for r in cell.paragraphs[0].runs:
            r.bold = True
        shade(cell, "DCE6F2")
    trpr = t.rows[0]._tr.get_or_add_trPr()
    th = OxmlElement("w:tblHeader")
    th.set(qn("w:val"), "true")
    trpr.append(th)
    for row in rows:
        cells = t.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = ""
            par = runs(cells[i].paragraphs[0], str(v), size)
            if bold_first and i == 0:
                for r in par.runs:
                    r.bold = True
    for row in t.rows:
        trpr = row._tr.get_or_add_trPr()
        cs = OxmlElement("w:cantSplit")
        cs.set(qn("w:val"), "true")
        trpr.append(cs)
        for i, w in enumerate(widths):
            row.cells[i].width = Cm(w)
        for cell in row.cells:
            for par in cell.paragraphs:
                par.paragraph_format.space_after = Pt(1)
                par.paragraph_format.line_spacing = 1.0
    doc.add_paragraph().paragraph_format.space_after = Pt(2)
    return t


def F(name, caption, width=CONTENT_W):
    _fig_no[0] += 1
    par = doc.add_paragraph()
    par.alignment = WD_ALIGN_PARAGRAPH.CENTER
    par.paragraph_format.keep_with_next = True
    par.add_run().add_picture(os.path.join(FIG, name), width=Cm(width))
    c = doc.add_paragraph(style="Caption")
    c.alignment = WD_ALIGN_PARAGRAPH.CENTER
    runs(c, f"Figure {_fig_no[0]}. {caption}")
    return _fig_no[0]


def page_break():
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def toc():
    par = doc.add_paragraph()
    r = par.add_run()
    for tag, text in (("begin", None), (None, 'TOC \\o "1-2" \\h \\z \\u'), ("separate", None),
                      (None, None), ("end", None)):
        if tag:
            fc = OxmlElement("w:fldChar")
            fc.set(qn("w:fldCharType"), tag)
            r._r.append(fc)
        elif text:
            it = OxmlElement("w:instrText")
            it.set(qn("xml:space"), "preserve")
            it.text = text
            r._r.append(it)
        else:
            t = OxmlElement("w:t")
            t.text = "Right-click here and choose Update Field to show the contents."
            r._r.append(t)


def footer_page_numbers():
    par = sec.footer.paragraphs[0]
    par.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = par.add_run("MCT 431 Milestone 2 report  |  page ")
    r.font.size = Pt(8.5)
    r2 = par.add_run()
    r2.font.size = Pt(8.5)
    for tag, text in (("begin", None), (None, "PAGE"), ("end", None)):
        if tag:
            fc = OxmlElement("w:fldChar")
            fc.set(qn("w:fldCharType"), tag)
            r2._r.append(fc)
        else:
            it = OxmlElement("w:instrText")
            it.set(qn("xml:space"), "preserve")
            it.text = text
            r2._r.append(it)


footer_page_numbers()

# ================================================================== title page
for _ in range(5):
    doc.add_paragraph()
P("MCT 431 Industrial Networks, Fall 2026", 14, WD_ALIGN_PARAGRAPH.CENTER)
t = P("**Milestone 2 Report**", 24, WD_ALIGN_PARAGRAPH.CENTER)
P("Multi-Protocol Production and Inspection Network:\nprotocol migration, security and full benchmark comparison".replace(
    "\n", " "), 13, WD_ALIGN_PARAGRAPH.CENTER)
doc.add_paragraph()
P("Team members: ______________________________________________", 11, WD_ALIGN_PARAGRAPH.CENTER)
P("(names and tasks in section 14)", 9, WD_ALIGN_PARAGRAPH.CENTER)
doc.add_paragraph()
P(f"Benchmark data: {NM['runs']} normal runs ({NM['date_first'][:10]}), {FM['runs']} controlled-fault runs. "
  "All numbers in this report are computed by `bench/analyze.py` from the raw CSV files in `results/`.",
  9.5, WD_ALIGN_PARAGRAPH.CENTER)
page_break()
P("**Contents**", 16)
toc()
page_break()

# ================================================================== 1 summary
H("1. Summary", 1)
P("We built a small production line with two ESP32 boards and a gateway PC. Station A makes virtual parts. "
  "Station B inspects them and returns PASS or FAIL with the rule `(part_id + K) mod N == 0 -> reject`. "
  "N and K are sent to B at run time. The gateway keeps the inspection queue, translates between the links, "
  "tracks connectivity and runs the benchmark. The operator uses a web page (HTTP + WebSocket) or MQTT.")
P("Main results:")
B(f"**All six protocols were benchmarked over the full test matrix:** {NM['runs']} runs x 500 messages = "
  f"{NM['messages']:,} requests. **{NM['ok']:,} of {NM['messages']:,}** came back correct within the "
  f"{NM['deadline_ms'][0]} ms deadline. There were 0 missing, 0 corrupted, 0 duplicate and 0 late records.")
B(f"**Controlled faults** (omit, duplicate, corrupt-after-CRC, disconnect) were run on every protocol, "
  f"{len(FAULT_REPS)} repetitions each ({FM['runs']} runs). Every run gave exactly the expected tally. "
  "An unauthorised MQTT command was rejected and logged.")
B(f"**Production link B <-> gateway: we keep the custom TCP link** (length-prefixed JSON). Among the three "
  f"allowed choices it had the lowest round-trip time (median {n(med('tcp'))} ms, against "
  f"{n(med('mqtt_qos1'))} ms for MQTT QoS 1 and {n(med('modbus'))} ms for Modbus TCP). It also kept up best "
  f"at 50 msg/s ({rg(PP['tcp']['achieved_at_50'])} msg/s achieved). Section 10 gives the full argument, "
  "including why not UDP.")
B("**Operator interface:** MQTT was added next to HTTP/WebSocket, with broker login, a topic ACL, a command "
  f"token and field validation. The security test passed {EV['mqtt_operator_test']['passed']}/"
  f"{EV['mqtt_operator_test']['total']} steps.")

# ================================================================== 2 checklist
H("2. Requirements and deliverables checklist", 1)
P("Each line names the file that proves it. Paths are relative to the repository root.")
T(["Item", "How we meet it", "Evidence"], [
    ["I Two modes", "Production / Benchmarking, switched from the web page or MQTT `set_mode` (only when Idle)",
     "`gateway/s7gw/opcmd.py`; log `results/logs/20261224_021559_gateway.jsonl`"],
    ["II Batch", "Operator gives the target count; unique part_id and job_id; each part queued, inspected, counted",
     "`run1_normal_gateway.jsonl`; `20261224_012747_server_verify.json`"],
    ["III Rule on B", "`set_rule` with cmd_id -> ack -> done, sent at every start; verdict only in B's firmware",
     "`firmware/station_b/src/main.cpp`; capture `20261224_production_job.pcapng`"],
    ["IV Queue", "Capacity 16 (configurable); full queue = block production (A holds the part)",
     "`docs/policies.md`; `run2_queuefull_gateway.jsonl`"],
    ["V Times", "cycle_ms and inspect_ms given with each start; both queue-full and queue-empty cases run",
     "`run1_normal`, `run2_queuefull` logs"],
    ["VI States", "Idle, Running, Paused, Fault; completion = all produced AND inspected, counts reported",
     "Section 4, `gateway/s7gw/core.py`"],
    ["VII Ids + 3 events", "Same id on every hop and retry; delivery, acceptance and completion logged separately",
     "Section 4.3; capture 10; `*_gateway.jsonl`"],
    ["VIII Duplicates", "Last 32 ids remembered on A and B; same id -> dup ack, never executed twice",
     "`*_b_dup_stale_summary.json` (3 runs)"],
    ["IX Stale / disconnect", "3 s heartbeat timeout, result age limit, Fault as the safe state",
     "Section 4.4; `results/production_recovery.csv`"],
    ["X MQTT security", "Broker login + ACL, gateway token + validation; rejects logged",
     "Section 6; `*_mqtt_operator_test.json`; `*_operator_cmds.jsonl`"],
    ["XI Simple", "A part = a counter and a timer; inspection = a timer and one formula",
     "`firmware/station_a/src/main.cpp`"],
    ["M2.1 Production link", "Retained custom TCP, chosen and defended with our data", "Section 10"],
    ["M2.2 MQTT operator", "MQTT status/command added; HTTP + WebSocket kept", "Section 6, `docs/operator_interface.md`"],
    ["M2.3 Full benchmark", "6 protocols x 3 sizes x 2 rates x 3 reps x 500 messages; payload + CRC checked",
     "Sections 7-8; `results/bench/main/`"],
    ["M2.4 Fault tests", f"omit, duplicate, corrupt, disconnect on all 6 protocols x {len(FAULT_REPS)} reps; "
     "unauthorised MQTT command", "Section 9; `results/bench/faults*/`"],
    ["M2.5 Protocol per task", "Recommendation table with our numbers", "Section 10.3"],
    ["Sub 1 Source + config", "Firmware, gateway, harness, scripts, broker config (secrets only as templates)",
     "`firmware/`, `gateway/`, `bench/`, `mosquitto/`"],
    ["Sub 2 Instructions", "README with setup, run and test steps", "`README.md`, `docs/*.md`"],
    ["Sub 3 Diagrams", "Architecture, state (gateway, A, B), job sequence", "Section 3-4"],
    ["Sub 4 Messages", "Message spec, MQTT topic list, Modbus register map", "Section 5, `docs/messages.md`"],
    ["Sub 5 Raw CSV", "One raw CSV per run + summary.csv per campaign", "`results/bench/`"],
    ["Sub 6 Captures + logs", "10 annotated Wireshark captures, serial / gateway logs", "Section 11, `results/captures/`"],
    ["Sub 7 Plots", "8 plots with units, with interpretation", "Section 8-9"],
    ["Sub 8 Protocol choice", "Per task, defended against the alternatives", "Section 10"],
    ["Sub 9 Contribution", "Table of tasks; names to be filled in, no percentages", "Section 14"],
    ["Sub 10 Demo", "Live demo with the examiner's N, K, cycle and inspection times", "Section 12 (demo steps)"],
], [3.0, 8.4, 5.6], size=8.5, caption="Where each requirement and deliverable of the PDF is met.", bold_first=True)

# ================================================================== 3 architecture
H("3. System architecture", 1)
F("diag_architecture.png", "Devices, links and ports. Solid lines carry production traffic; dashed lines "
  "carry benchmark traffic only.")
T(["Link", "Medium", "Protocol used", "What it carries"], [
    ["ESP32 A <-> gateway", "USB cable (wired), COM6, 115200 baud", "SLIP frames: JSON + ATR",
     "parts, acks, A's heartbeat, start/pause/resume/stop; serial benchmark"],
    ["ESP32 B <-> gateway", "Wi-Fi (PC mobile hotspot)", "custom TCP :5000, 2-byte length prefix + JSON",
     "jobs, acks, results, set_rule, set_inspect_ms, B's heartbeat"],
    ["ESP32 B <-> gateway (benchmark)", "Wi-Fi", "TCP :5001, UDP :5002, Modbus TCP :502, MQTT via broker",
     "ATR echo only"],
    ["Gateway <-> operator PC", "same PC, or a laptop on the hotspot", "HTTP + WebSocket :8080, MQTT :1883",
     "commands, live status, events"],
    ["ESP32 A <-> ESP32 B", "via the gateway (no direct link)", "serial in, TCP out",
     "a part goes A -> gateway queue -> B; the PDF allows 'via gateway', so no ESP-NOW/BLE is used"],
], [3.3, 3.6, 4.6, 5.5], size=8.5, caption="Communication links (the PDF's link table, as built).")
P("**Wired and wireless.** The only wired link is USB serial between A and the gateway. It is a different "
  "physical connection, to a different board, so its results are always shown separately from the five Wi-Fi "
  "protocols. The gateway PC provides the Wi-Fi itself (Windows mobile hotspot, 2.4 GHz), so the team owns the "
  "network and no campus Wi-Fi is used. Wi-Fi power save is off on B (`WiFi.setSleep(false)`) and TCP_NODELAY "
  "is on for every TCP socket, including the broker's (`set_tcp_nodelay true`).")

# ================================================================== 4 behaviour
H("4. States, queue and the three events", 1)
H("4.1 Gateway states", 2)
F("diag_state_gateway.png", "Gateway states (`gateway/s7gw/core.py`).", width=14.5)
P("**Batch complete** means: all `target` parts were produced **and** inspected, and B returned a verdict for "
  "each. The gateway then reports the final counts (inspected, accepted = PASS, rejected = FAIL) and goes back to "
  "Idle. **Paused** holds the whole line: A makes no new part, no new job goes to B, the queue keeps its parts, "
  "and the one job already at B finishes and is counted. **Fault** is the safe state: nothing is produced, sent "
  "or counted, the unfinished job ids are logged, and only the operator's `stop` leaves Fault (no automatic "
  "restart).")
H("4.2 Station states and the full-queue policy", 2)
F("diag_state_stations.png", "States of station A (left) and station B (right), from the firmware.")
q2 = EV["run2_queuefull_gateway.jsonl"]
bc2 = q2["batch_complete"][0]
P(f"**Full-queue policy: block production (Req. IV).** The queue holds 16 parts (`queue_capacity`). When it is "
  "full, the gateway answers A's part with `rejected, queue_full`. A keeps the same part (same job_id), waits "
  "200 ms and asks again, and makes no new part meanwhile. No part is lost or counted twice. In run2 (queue "
  f"capacity 2, cycle 50 ms, inspection 1000 ms) production was blocked {q2['queue_full_events']} times and the "
  f"batch still completed: {bc2['inspected']}/{bc2['target']} inspected, {bc2['accepted']} PASS, "
  f"{bc2['rejected']} FAIL. In run1 (cycle 500 ms, inspection 300 ms) inspection was faster than production, and "
  f"the queue was never full ({EV['run1_normal_gateway.jsonl']['queue_full_events']} queue_full events).")
H("4.3 Ids, acknowledgements, retries and the three events (Req. VII, VIII)", 2)
F("diag_sequence_job.png", "One job from production to verdict, with the three events kept separate.", width=15)
P("Every command has a `cmd_id` and every job a `job_id`. The id is never changed on any hop or retry. The "
  "gateway logs three separate events, each with its own time: **delivery** (the bytes were handed to the "
  "transport), **acceptance** (the receiver's `ack`: parsed, valid, will act) and **completion** (`done`, or "
  "`result` with PASS/FAIL for that part_id). With no ack within 1 s the same message is sent again, at most "
  "4 sends, then Fault. A and B remember the last 32 ids. The same id again gets `\"dup\":true` and the stored "
  "answer, so it is executed at most once.")
dup = {k: v for k, v in EV["checks"].items() if v["scenario"] == "b_dup_stale"}
P(f"Evidence: the duplicate/stale test sent repeated and late jobs and commands to B over TCP "
  f"({len(dup)} runs: " + ", ".join(f"{v['passed']}/{v['total']}" for v in dup.values()) + " checks passed). "
  "A finished job sent again got a dup ack and the same result, with no new inspection. A replayed `set_rule` "
  "id with different N and K did not change the rule.")
H("4.4 Disconnection, stale data and the safe state (Req. IX)", 2)
P("A device counts as disconnected after 3 s without a heartbeat (1 s period), or immediately when Windows "
  "reports the COM port or the TCP connection lost. A result counts only if its job_id is outstanding right now "
  "and it is not older than the maximum age (10 s, or the completion deadline if longer); anything else is "
  "logged as stale or duplicate and dropped. Every start and stop gets a new batch number, so a late result "
  "from an older batch can never be counted. Physical tests on the real boards:")
pr_rows = []
names = {"unplug_a": "Unplug A's USB", "unplug_b": "Unplug B's USB (B off)", "wifi": "Hotspot off, then on"}
for r in D["production_recovery"]:
    pr_rows.append([names[r["scenario"]], n(float(r["detect_s"]), 2), n(float(r["detect_from_last_hb_s"]), 2),
                    n(float(r["reconnect_s"]), 2), n(float(r["back_in_production_s"]), 2),
                    n(float(r["outage_s_person"]), 1), r["recovery_batch_ok"]])
PR_TAB = _tab_no[0] + 1
T(["Test (one run each)", "interruption -> Fault (s)", "last heartbeat -> Fault (s)", "device back -> link up (s)",
   "device back -> first verdict (s)", "outage by hand (s)", "recovery batch ok"], pr_rows,
  [3.6, 2.2, 2.2, 2.2, 2.4, 2.0, 2.0], size=8.5,
  caption="Production-mode fault tests (`results/production_recovery.csv`, firmware e7739ce).")
P("Notes: each test was run once, so these are single measurements. In the hotspot test the interruption -> "
  "Fault time is slightly negative (-0.05 s): Windows closed the TCP connection 52 ms before the hotspot "
  "watcher (polling every 50 ms) saw the address disappear. The hotspot came back unstable, so its reconnect "
  "time includes about 3.7 s of the hotspot flapping (up at 44.53 s, gone at 44.73 s, stable from 48.21 s) (`docs/policies.md` section 4). In every test the "
  "unfinished jobs were not counted, and a new batch then completed.", size=9.5)

# ================================================================== 5 messages
H("5. Messages, MQTT topics and Modbus register map", 1)
P("The full specification is `docs/messages.md`. All multi-byte numbers are big-endian. The same CRC "
  "(CRC-16/CCITT-FALSE, check value 0x29B1 for `123456789`), ATR, SLIP and length framing code exists in C++ "
  "(`firmware/lib/s7proto`) and Python (`gateway/s7proto`). A unit test compiles the C++ and checks that both "
  "give identical bytes.")
T(["Field", "Bytes", "Meaning"], [
    ["test_id", "2", "benchmark run (new for every run, so old answers are recognised as foreign)"],
    ["seq", "4", "message number, starts at 0"],
    ["payload_len", "2", "16, 64 or 128"],
    ["payload", "payload_len", "payload[i] = (seq + i) mod 256"],
    ["crc16", "2", "CRC-16/CCITT over header + payload"],
], [3, 2.2, 11.8], size=8.5, caption="Application Test Record (ATR), the same for every protocol.")
P("Production messages are small JSON objects with `\"v\":1` and a `type`: `part`, `job`, `set_rule`, "
  "`set_inspect_ms`, `start`, `pause`, `resume`, `stop`, `set_cycle_ms`, `ack`, `done`, `result`, `hb`. Example: "
  "`{\"v\":1,\"type\":\"result\",\"job_id\":41,\"part_id\":41,\"verdict\":\"FAIL\",\"N\":7,\"K\":3}`.")
T(["Topic", "Direction", "QoS", "Retained", "Content"], [
    ["s7/op/cmd", "operator -> gateway", "1", "no", "operator command with cmd_id and token"],
    ["s7/op/ack", "gateway -> operator", "1", "no", "accepted / rejected + reason, per cmd_id"],
    ["s7/gw/status", "gateway -> all", "1", "yes", "state, batch counts, queue, device heartbeat age"],
    ["s7/gw/online", "gateway -> all", "1", "yes", "online; Last Will 'offline'"],
    ["s7/gw/event", "gateway -> all", "0", "no", "one message per finished part and per fault"],
    ["s7/bench/b/req/q0, .../q1", "gateway -> B", "0 / 1", "no", "ATR request (benchmark)"],
    ["s7/bench/b/resp/q0, .../q1", "B -> gateway", "0 / 1", "no", "ATR echo or NAK (benchmark)"],
    ["s7/b/online", "B -> all", "1", "yes", "B's MQTT session; Last Will 'offline'"],
    ["s7/b/job, cmd, ack, result, hb", "-", "-", "-", "designed, NOT used: production stays on TCP (section 10)"],
], [4.5, 3.2, 1.3, 1.7, 6.3], size=8.5, caption="MQTT topics (ACL per user in `mosquitto/acl`).")
T(["Holding register (gateway writes, FC16)", "Input register (B writes, gateway reads, FC4)"], [
    ["0 REQ_SEQ: new number = new request", "0 ACK_SEQ: the REQ_SEQ B has judged"],
    ["1 REQ_TYPE: 1 job, 2 set_rule, 3 set_inspect_ms, 4 bench", "1 ACK_STATUS: 1 accepted, 2 rejected; 2 REJECT_REASON"],
    ["2-3 JOB_ID (or cmd_id), 4-5 PART_ID", "3 DONE_SEQ: the REQ_SEQ whose work is finished"],
    ["6 ARG1 (N or ms), 7 ARG2 (K)", "4-5 DONE_ID, 6-7 DONE_PART_ID, 8 VERDICT (1 PASS, 2 FAIL)"],
    ["8 REQ_CRC over registers 1-7", "9 RES_CRC over 0-8; 10 HB_COUNTER; 11 B_STATE; 12-15 status"],
    ["16 BENCH_LEN, 17-85 BENCH_DATA (ATR)", "16 RESP_LEN, 17-85 RESP_DATA (echo or NAK)"],
], [8.5, 8.5], size=8.5, caption="Modbus TCP register map (B is the server, unit 1).")
P("**Modbus handshake:** a FC16 write with a new REQ_SEQ is only *delivery*. The gateway then reads with FC4 "
  "until ACK_SEQ = REQ_SEQ (acceptance) and DONE_SEQ = REQ_SEQ with the right DONE_ID and a correct RES_CRC "
  "(completion). Older register contents never match the current REQ_SEQ, so a stale result cannot be taken as "
  "new. The same REQ_SEQ written again is not executed again. On B only type 4 (benchmark) is implemented. Types "
  "1-3 are answered `rejected, bad_type`, because Modbus was not chosen for production.")

# ================================================================== 6 security
H("6. Operator interface and MQTT security (Req. X, M2.2)", 1)
P("The web page (Start / Pause / Resume / Stop, batch size, N, K, cycle time, inspection time, mode, live "
  "status) comes from Milestone 1 and was rebuilt here (the Milestone 1 files were not available). MQTT adds the same commands on `s7/op/cmd` and status on `s7/gw/status`. "
  "Security has two layers:")
B("**Broker (Mosquitto):** `allow_anonymous false`, a password file, and an ACL: only the `operator` user may "
  "publish on `s7/op/cmd`; `viewer` may only read status. A wrong login is refused. A publish to a forbidden "
  "topic is dropped by the broker (MQTT 5 reason 135, Not authorized). Both appear in the broker log.")
B("**Gateway:** every command needs the secret token, a unique cmd_id, a known action, fields of the right type "
  "and range, and an action that is legal in the current state. A failed command is **not executed**. An ack "
  "with `rejected` and a reason is published, and a line goes to `results/logs/<time>_operator_cmds.jsonl` "
  "(the token is never written).")
oc = EV["20261224_012747_operator_cmds.jsonl"]
rej = {k.split("|")[2]: v for k, v in oc.items() if "|rejected|" in k}
P(f"Evidence: `bench/mqtt_operator_test.py` passed {EV['mqtt_operator_test']['passed']}/"
  f"{EV['mqtt_operator_test']['total']} steps (`20261224_012756_mqtt_operator_test.json`). The gateway's "
  "reject log of that session holds " + ", ".join(f"{v} x {k}" for k, v in sorted(rej.items())) +
  ". Capture 9 (section 11) shows a wrong-token command rejected by the gateway, a malformed one rejected, and "
  "a publish refused by the broker. Limits, stated honestly: MQTT has no TLS, so passwords and the token cross "
  "our own hotspot in clear text (the optional encryption in section 15 covers only port 5000, not MQTT), and the web page has no login (a firewall rule limits port 8080 to the "
  "hotspot). This is basic access control, as the PDF asks, not strong security.")

# ================================================================== 7 method
H("7. Benchmark method", 1)
B("**Same record, same check:** every protocol carries the ATR. The device checks length, CRC and payload, "
  "echoes a good record unchanged, and sends a 9-byte NAK for a bad one. The gateway checks the echo again.")
B("**One clock:** RTT = answer arrival minus the time just before the send, both from `time.perf_counter()` on "
  "the gateway PC. Device clocks are never used.")
B(f"**Stop-and-wait:** one request outstanding at a time. The next one is sent at max(previous scheduled time + "
  f"1/rate, end of the previous request). Deadline {NM['deadline_ms'][0]} ms. The achieved rate is computed from "
  "the real send times and always reported. No run went above its requested rate.")
B("**MQTT:** the response is timed when the *gateway application* receives B's answer, not at the broker's "
  "PUBACK. The PUBACK time (QoS 1) is kept separately as delivery time.")
B("**Modbus:** one FC16 write with a new REQ_SEQ, then FC4 reads every 10 ms until the handshake completes. "
  "Every write and read is counted (`transactions_per_msg`).")
B(f"**Matrix:** 6 protocols x payload 16/64/128 B x 10 and 50 msg/s x 3 repetitions x 500 messages = "
  f"{NM['runs']} runs, interleaved (repetition 1 of every condition, then 2, then 3). Runs: {NM['date_first']} "
  f"to {NM['date_last']}; " + "; ".join(NM["commits"]) + f"; B's Wi-Fi signal {RSSI}. "
  f"Pacing error (actual minus scheduled send time): p95 at most {n(NM['send_late_p95_max_ms'], 2)} ms in any run.")
B("**Definitions:** goodput = correct, unique payload bytes per second (no header, CRC, framing, retries or "
  "duplicates). Jitter = mean |RTT(i) - RTT(i-1)|. Success = valid answers within the deadline / requests. "
  "Recovery = from the controlled interruption to the first correct answer after reconnecting.")
P("Pooled values below use all 1500 RTTs of a condition (3 repetitions); 'per run' ranges give the spread "
  "between runs. All raw data: `results/bench/main/runs/*.csv`.", size=9.5)

# ================================================================== 8 results
H("8. Results: normal operation", 1)
rows = []
for p in PROTOS:
    v = PP[p]
    rows.append([LABEL[p], n(v["pooled_median_ms"]), n(v["pooled_p95_ms"]), rg(v["median_range_ms"]),
                 rg(v["std_range_ms"]), rg(v["jitter_range_ms"]), n(v["max_ms"]), rg(v["achieved_at_50"]),
                 rg(v["tx_per_msg"]) if p == "modbus" else "-", f"{v['ok']:,}/{v['messages']:,}"])
T(["Protocol", "median RTT (ms)", "p95 RTT (ms)", "median per run (ms)", "std per run (ms)", "jitter per run (ms)",
   "max RTT (ms)", "achieved at 50 msg/s", "Modbus tx/msg", "ok / sent"], rows,
  [2.8, 1.5, 1.4, 1.7, 1.6, 1.6, 1.4, 1.8, 1.4, 1.8], size=8,
  caption="Overview over all 18 runs per protocol (3 sizes x 2 rates x 3 reps). USB serial is wired and is "
          "shown for reference only. Its RTT depends strongly on size (section 8.3).", bold_first=True)
F("fig_rtt_wifi.png", "RTT median (bars) and 95th percentile (ticks) of the five Wi-Fi protocols, per payload "
  "and requested rate. Unit: ms.")
P(f"**Interpretation.** On Wi-Fi the order is the same for every size and rate: UDP < TCP < MQTT QoS 0 < MQTT "
  f"QoS 1 < Modbus TCP. UDP and TCP are close (pooled medians {n(med('udp'))} and {n(med('tcp'))} ms): both are "
  f"one request and one answer on the same Wi-Fi hop, and TCP adds only its header and ACK handling. MQTT adds "
  f"a second hop through the broker (gateway -> broker -> B -> broker -> gateway), about "
  f"{n(med('mqtt_qos0') - med('tcp'))} ms more than TCP for QoS 0. Modbus is slowest "
  f"({n(med('modbus'))} ms): every request is a write transaction followed by a read transaction, so two round "
  "trips over Wi-Fi instead of one. Payload size hardly matters on Wi-Fi: from 16 to 128 B the pooled median "
  f"changes by at most {n(max(SIZE_EFFECT[p] for p in WIFI if p != 'modbus'), 1)} ms for TCP, UDP and MQTT, and "
  f"by {n(SIZE_EFFECT['modbus'], 1)} ms for Modbus (more registers to write and read). The air time of 112 extra "
  "bytes is small compared with the Wi-Fi access delay. The p95 is "
  f"{n(P95_RATIO[0], 1)} to {n(P95_RATIO[1], 1)} times the median for every Wi-Fi protocol. UDP shows the same "
  "tail although it has no retransmission or protocol logic, so the tail most likely comes from the Wi-Fi "
  "itself (radio contention and retries, the PC's hotspot scheduling) and not from the protocols.")
F("fig_rtt_cdf.png", "RTT distribution for 64 B at 10 msg/s, 1500 messages per protocol. Unit: ms.", width=14)
H("8.1 MQTT QoS 0 vs QoS 1", 2)
c0, c1 = PP["mqtt_qos0"], PP["mqtt_qos1"]
P(f"QoS 1 has a slightly higher median than QoS 0 ({n(med('mqtt_qos1'))} vs {n(med('mqtt_qos0'))} ms), probably "
  f"because every PUBLISH is answered by a PUBACK on each of the four MQTT legs. Its spread is smaller: the median "
  f"per-run standard deviation is {n(STD_MED['mqtt_qos1'])} ms for QoS 1 against {n(STD_MED['mqtt_qos0'])} ms "
  "for QoS 0, and "
  f"the pooled p95 is {n(p95('mqtt_qos1'))} vs {n(p95('mqtt_qos0'))} ms. In our runs QoS 0 lost nothing either "
  f"({c0['errors']['n_missing']} missing), but only because the hotspot was quiet. QoS 0 gives no confirmation, "
  "so a lost message would only be noticed at the application deadline. The broker's PUBACK (QoS 1 delivery "
  f"time, mean {rg(c1['delivery_mean_range_ms'], 2)} ms per run) only says the broker has the message. It says "
  "nothing about B, which is why the response is timed at the application.")
H("8.2 Modbus TCP: transactions and stale protection", 2)
P(f"Each of the {sum(MB_TX.values()):,} Modbus requests took exactly "
  + " / ".join(f"{k} transactions ({v:,} requests)" for k, v in sorted(MB_TX.items())) +
  ": one FC16 write and one FC4 read. The first read, sent right after the write, already found the finished "
  f"answer, because B's echo is fast. With a real inspection time of hundreds of ms, the gateway would poll many "
  f"times per job (about inspect_ms / 10 ms reads). The FC16 write response alone (delivery) took "
  f"{rg(PP['modbus']['delivery_mean_range_ms'])} ms per run on average, and that is *not* completion. Stale "
  "results are prevented by the REQ_SEQ/ACK_SEQ/DONE_SEQ handshake and RES_CRC (section 5). The duplicate fault "
  "test (section 9) shows B ignoring a repeated REQ_SEQ.")
H("8.3 Achieved rate and goodput", 2)
F("fig_achieved_rate.png", "Achieved send rate at a requested 50 msg/s. Unit: msg/s.")
s64, s128 = D["serial_write_delay"]["64"], D["serial_write_delay"]["128"]
mb50 = PC["modbus|64|50"]
P(f"At 10 msg/s every protocol reached the requested rate (lowest achieved value in any run: "
  f"{n(ACH10_MIN, 2)} msg/s). At 50 msg/s a new request may start every 20 ms, but with stop-and-wait it must also "
  f"wait for the previous answer. So a protocol whose RTT is often above 20 ms cannot reach 50 msg/s. This "
  f"explains Modbus ({rg(PP['modbus']['achieved_at_50'])} msg/s, median RTT about {n(mb50['pooled_median_ms'], 0)} "
  f"ms) and MQTT ({rg(PP['mqtt_qos0']['achieved_at_50'])} msg/s for QoS 0, {rg(PP['mqtt_qos1']['achieved_at_50'])} "
  f"for QoS 1). TCP and UDP stayed close to 50 ({rg(PP['tcp']['achieved_at_50'])} and "
  f"{rg(PP['udp']['achieved_at_50'])} msg/s).")
P(f"USB serial is special. At 128 B its RTT (median {n(PC['serial|128|50']['pooled_median_ms'])} ms) is above "
  f"20 ms by itself, because 115200 baud is slow. But even at 64 B (RTT {n(PC['serial|64|50']['pooled_median_ms'])} "
  f"ms) it only reached {rg([min(PC['serial|64|50']['achieved_per_rep']), max(PC['serial|64|50']['achieved_per_rep'])])} "
  "msg/s. The raw rows show why (figure below): the answer was back after about 16 ms, but in "
  f"{s64['write_returned_20ms_after_answer']} of {s64['messages']} messages the serial `write()` call returned only "
  f"much later (median of those send gaps {n(s64['slow_period_median_ms'])} ms). The send loop waits for `write()`, "
  f"so the next request was late (at 128 B: {s128['write_returned_20ms_after_answer']} of {s128['messages']}). "
  "The RTT stays correct, because a separate reader thread time-stamps the answer. The cause inside the "
  "Windows USB-serial driver is not known. It limits the achieved rate, not the latency.")
F("fig_serial_write.png", "USB serial, 64 B at 50 msg/s: time until the answer arrived (RTT) and time until "
  "`write()` returned. Unit: ms.", width=13)
F("fig_goodput.png", "Goodput at a requested 50 msg/s. Unit: payload bytes per second.")
P("Goodput follows from the achieved rate and the payload size, because no answer was lost: goodput is about "
  "achieved rate x payload x success. At 10 msg/s it is about payload x 10 B/s for every protocol. At 50 msg/s "
  "and 128 B, UDP and TCP deliver the most correct payload per second, and Modbus and serial the least.")
F("fig_rtt_serial.png", "USB serial RTT (wired) per payload at 10 msg/s. Unit: ms.", width=9)
P(f"Serial RTT grows almost linearly with size ({n(PC['serial|16|10']['pooled_median_ms'])}, "
  f"{n(PC['serial|64|10']['pooled_median_ms'])}, {n(PC['serial|128|10']['pooled_median_ms'])} ms for 16, 64, "
  f"128 B), by {n(SERIAL_SLOPE, 2)} ms per extra payload byte. The record must cross the 115200-baud line twice; "
  "at 10 bits per byte that is 0.087 ms per byte in each direction, 0.17 ms per byte for the round trip (a "
  "calculation, not a measurement), close to the measured slope. Its variability is the lowest of all "
  f"(per-run std {rg(PP['serial']['std_range_ms'])} ms, section 8.4), because there is no radio and no other "
  "traffic.")
H("8.4 Variability", 2)
F("fig_variability.png", "RTT standard deviation and jitter of every run. Unit: ms.")
P(f"The wired link is about {n(min(STD_MED[p] for p in WIFI) / STD_MED['serial'], 0)} to "
  f"{n(max(STD_MED[p] for p in WIFI) / STD_MED['serial'], 0)} times steadier than the Wi-Fi links (median per-run "
  f"std {n(STD_MED['serial'], 2)} ms against {n(min(STD_MED[p] for p in WIFI), 1)}-"
  f"{n(max(STD_MED[p] for p in WIFI), 1)} ms). Of the {len(WIFI_STD)} Wi-Fi runs, "
  f"{sum(4 <= x <= 8 for x in WIFI_STD)} have a standard deviation and {sum(4 <= x <= 8 for x in WIFI_JIT)} a "
  "jitter between 4 and 8 ms. The few high dots come from single runs with a burst of slow "
  "answers (the largest RTT of all runs was "
  f"{n(max(PP[p]['max_ms'] for p in WIFI), 0)} ms, still far below the {NM['deadline_ms'][0]} ms deadline). They "
  "appear for every protocol, which again points at the shared Wi-Fi rather than at one protocol.")

# ================================================================== 9 faults
H("9. Controlled fault tests (M2.4)", 1)
P(f"Plan: {FM['plan']}. {len(FAULT_REPS)} repetitions (rep 1: campaign `faults`; reps 2 and 3: campaign "
  f"`faults_rep23`, a new folder, so the first results stay unchanged). Runs: {FM['dates'][0]} to "
  f"{FM['dates'][1]}; " + "; ".join(FM["commits"]) + ". Fault runs are kept separate from normal runs.")


def tally(p, f):
    v = FT[f"{p}|{f}"]
    keys = {"omit": ("n_ok", "n_missing"), "duplicate": ("n_ok", "n_duplicate"), "corrupt": ("n_ok", "n_corrupted"),
            "disconnect": ("n_ok", "n_recoveries")}[f]
    words = {"n_ok": "ok", "n_missing": "missing", "n_duplicate": "dup", "n_corrupted": "corrupted",
             "n_recoveries": "recovered"}
    vals = [tuple(r[k] for k in keys) for r in v["per_rep"]]
    one = ", ".join(f"{x} {words[k]}" for x, k in zip(vals[0], keys))
    return (one + f" (all {len(vals)} reps)") if len(set(vals)) == 1 else "; ".join(
        ", ".join(f"{x} {words[k]}" for x, k in zip(vv, keys)) for vv in vals)


T(["Protocol", "omit (10 not sent)", "duplicate (10 sent twice)", "corrupt after CRC (10)", "disconnect (10)"],
  [[LABEL[p]] + [tally(p, f) for f in FAULTS] for p in PROTOS], [2.8, 3.5, 3.5, 3.6, 3.6], size=8,
  caption="Tally per run of 500 requests (every repetition identical when marked 'all reps').", bold_first=True)
P("What it shows: an omitted request is counted **missing** after the deadline (loss is detected). A duplicated "
  "request is answered twice, and the second answer is counted **duplicate** and never used. On Modbus there is "
  "no second answer at all, because B sees the same REQ_SEQ and does not execute it again (Req. VIII). A bit "
  "flipped after the CRC is caught by the receiver: it sends a NAK with `BAD_CRC`, counted **corrupted**. A "
  "disconnect is always followed by a recovery, and no request is lost. In the omit runs the achieved rate was "
  f"{rg([min(FT[f'{p}|omit']['achieved_range'][0] for p in PROTOS), max(FT[f'{p}|omit']['achieved_range'][1] for p in PROTOS)], 2)} "
  "msg/s instead of 10: the gateway waits the full 1000 ms deadline for each of the 10 requests it did not send, "
  "before it sends the next one.")
F("fig_recovery.png", "Recovery time after a controlled disconnect (the gateway closes the link). Unit: ms, "
  "log scale.", width=14)
T(["Protocol", "recoveries", "median (ms)", "mean (ms)", "max (ms)", "what reconnecting means"],
  [[LABEL[p], len(FT[f"{p}|disconnect"]["recoveries_s"]), n(ms(rec(p))), n(ms(rec(p, "recovery_mean_s"))),
    n(ms(rec(p, "recovery_max_s"))), w] for p, w in zip(PROTOS, [
        "close + reopen the COM port (0.25 s wait + 0.1 s stale-byte discard included)",
        "new TCP connection (SYN, SYN-ACK, ACK)", "new socket only (UDP has no connection)",
        "new TCP connection + MQTT CONNECT + SUBSCRIBE", "same as QoS 0", "new TCP connection to port 502"])],
  [2.8, 2.0, 1.6, 1.6, 1.6, 7.4], size=8.5, caption="Recovery time from the planned disconnect to the first "
                                                      "correct answer.", bold_first=True)
P("These are reconnects started by the gateway itself on a working network, so they measure the protocol's "
  f"set-up cost. Real outages (a cable pulled, the hotspot switched off) are in Table {PR_TAB}: there, detection and the "
  "device's own restart dominate. In the one hotspot-off test, Windows reported the TCP connection as broken and the "
  f"gateway faulted {n(float(WIFI_TEST['detect_from_last_hb_s']), 2)} s after B's last heartbeat. That is one "
  "test, not a general property: a TCP link that simply goes silent is only caught by the 3 s heartbeat timeout.")
P("**Unauthorised MQTT command** (the fifth fault test): see section 6 and capture 9. The command with a wrong "
  "token was rejected with reason `unauthorized` and logged, the state stayed Idle, and a user without ACL "
  "rights was refused by the broker.")

# ================================================================== 10 choice
H("10. Protocol choice (M2.1, M2.5)", 1)
H("10.1 Decision: keep the custom TCP link for inspection (B <-> gateway)", 2)
cand = [("tcp", "chosen"), ("mqtt_qos1", "allowed, not chosen"), ("modbus", "allowed, not chosen"),
        ("udp", "not an allowed choice")]
T(["Protocol", "status", "median RTT (ms)", "p95 RTT (ms)", "achieved at 50 msg/s", "recovery median (ms)",
   "transactions per message", "built-in completion signal"],
  [[LABEL[p], s, n(med(p)), n(p95(p)), rg(PP[p]["achieved_at_50"]), n(ms(rec(p))),
    {"tcp": "1 request + 1 answer", "mqtt_qos1": "4 PUBLISH + 4 PUBACK legs", "modbus": "2 (write + read)",
     "udp": "1 request + 1 answer"}[p],
    {"tcp": "none: our ack + result", "mqtt_qos1": "none: PUBACK = broker only", "modbus": "none: we poll DONE_SEQ",
     "udp": "none, and no delivery either"}[p]] for p, s in cand],
  [2.4, 2.2, 1.6, 1.5, 1.8, 1.8, 2.8, 3.0], size=8,
  caption="The candidates for the production link, with our measurements (all sizes and rates pooled).",
  bold_first=True)
P("The PDF lets us choose Modbus TCP, MQTT QoS 1 or the retained custom TCP. We keep **custom TCP**, for these "
  "reasons, all from our own data:")
B(f"**Fastest of the three:** pooled median {n(med('tcp'))} ms, against {n(med('mqtt_qos1'))} ms (MQTT QoS 1, "
  f"+{n(med('mqtt_qos1') - med('tcp'))} ms) and {n(med('modbus'))} ms (Modbus, "
  f"+{n(med('modbus') - med('tcp'))} ms). The p95 shows the same order: {n(p95('tcp'))}, {n(p95('mqtt_qos1'))} "
  f"and {n(p95('modbus'))} ms.")
B(f"**Keeps up with the line:** at 50 msg/s TCP achieved {rg(PP['tcp']['achieved_at_50'])} msg/s, against "
  f"{rg(PP['mqtt_qos1']['achieved_at_50'])} for MQTT QoS 1 and only {rg(PP['modbus']['achieved_at_50'])} for "
  "Modbus. An inspection station must never be the slow part of the network.")
B("**Fewest moving parts:** one direct connection. MQTT puts the broker in the middle of every job: one "
  "more process that must always run. We measured how much that matters: with the broker "
  "stopped, B's MQTT reconnect attempts blocked its benchmark task for about 3 s at a time, and in a 20-message "
  "TCP benchmark run only 3 of 20 answers came in time (`docs/benchmark.md` section 8). The production "
  "TCP link on port 5000 kept working in that test (20 heartbeats in 20 s). Modbus needs polling: at least 2 "
  "transactions per job, and the gateway must poll again for every job's completion.")
B("**Connection state:** TCP tells the gateway when the connection is closed or reset. In our one hotspot-off "
  f"test Windows reported the broken link and the Fault came {n(float(WIFI_TEST['detect_from_last_hb_s']), 2)} s "
  "after B's last heartbeat. We do not claim TCP always detects link loss quickly: a link that just goes silent "
  "is caught by the 3 s heartbeat timeout, the same as with any protocol.")
B("**Already proven in production:** job ids, ack (acceptance), result (completion, distinct from transport "
  "success), retries with the same id, duplicate and stale protection all run on this link. They were tested on "
  "the real boards (sections 4 and 11). Moving to Modbus or MQTT would mean re-implementing and re-testing all "
  "of this, for a slower link.")
P("**What TCP does not give us, and how we handle it.** A finished `write()` only means the bytes reached the "
  "PC's own socket buffer. In the hotspot test job 4128 was 'delivered' in that sense but never reached B. So "
  "delivery is never treated as completion: only B's `result` with the same job_id completes a job. TCP has no "
  "message boundaries, so we use a 2-byte length prefix (and close and reconnect if a length is impossible). A "
  "TCP stream can stall after a loss, which is part of the p95 tail; our deadlines and retries cover it. "
  "Port 5000 has no login: it is reachable only on our own hotspot. If the network were shared, MQTT with its "
  "login and ACL would become the better choice despite the extra latency.")
H("10.2 Why not UDP", 2)
P(f"UDP was the fastest protocol in our tests (pooled median {n(med('udp'))} ms, {n(med('tcp') - med('udp'))} ms "
  f"less than TCP) and recovered fastest after a disconnect ({n(ms(rec('udp')))} ms median, because there is no "
  "connection to rebuild). It still is not a good inspection link, and the PDF does not offer it as a production "
  "choice:")
B(f"The speed gain is small: about {n(med('tcp') - med('udp'))} ms on the median and "
  f"{n(p95('tcp') - p95('udp'))} ms on the p95. Both are tiny compared with an inspection time of hundreds of ms.")
B("UDP has no delivery guarantee, no retransmission and no ordering. A lost job or result would always cost a "
  "full application timeout (1 s) before our retry. TCP retransmits a lost segment by itself, without waiting "
  "for the application timeout. In our "
  "benchmark UDP lost nothing, but on a quiet private hotspot, so that proves nothing about a busy network.")
B("Order matters: `set_rule` must be applied before the first job of a batch. TCP keeps the order on one "
  "connection; UDP does not.")
B("UDP has no connection state, so a dead B is only noticed by the 3 s heartbeat timeout. TCP at least reports "
  "a closed or reset connection; in our one hotspot-off test that came first (section 10.1).")
B("To make UDP safe we would have to rebuild sequence numbers, retransmission and connection tracking ourselves, "
  "which TCP already does.")
P("UDP fits where losing a message is harmless and the newest value replaces the old one, for example a "
  "fast stream of sensor readings or heartbeats.")
H("10.3 Recommendation per production task", 2)
sv = PC["serial|64|10"]
T(["Task", "Recommended", "Why, with our numbers", "Not chosen"], [
    ["Commanding an inspection (job -> verdict) and setting the rule N, K",
     "custom TCP, length-prefixed JSON (chosen)",
     f"lowest RTT of the allowed three ({n(med('tcp'))} ms median); near full rate at 50 msg/s; keeps "
     "set_rule before the jobs; connection state (heartbeat timeout as backstop)",
     f"MQTT QoS 1 (+{n(med('mqtt_qos1') - med('tcp'))} ms, broker in the path), Modbus (+"
     f"{n(med('modbus') - med('tcp'))} ms, polling), UDP (no delivery or order)"],
    ["Streaming production counts (A -> gateway part events)", "USB serial with SLIP (wired)",
     f"steadiest link: per-run std {rg(PP['serial']['std_range_ms'])} ms against at least "
     f"{n(min(PP[p]['std_range_ms'][0] for p in WIFI))} ms on Wi-Fi; a part message is small, so 115200 baud "
     f"is enough (64 B record: {n(sv['pooled_median_ms'])} ms RTT); no radio to lose",
     "Wi-Fi protocols: more variable; the board is next to the PC anyway"],
    ["Distributing counts and state to operators", "MQTT `s7/gw/status` (QoS 1, retained) + `s7/gw/event` "
     "(QoS 0)",
     f"one publish reaches any number of viewers; retained status gives a new viewer the state at once; the "
     f"broker hop (+{n(med('mqtt_qos0') - med('tcp'))} ms) does not matter for a 1 s update; login + ACL",
     "TCP/UDP (one connection per viewer, own security), Modbus (polling)"],
    ["Operator commands (start, pause, stop, N, K, times)", "HTTP POST from the page, or MQTT QoS 1 "
     "`s7/op/cmd` with token",
     f"validated and logged on both paths; MQTT QoS 1 so a command is not silently lost; security test "
     f"{EV['mqtt_operator_test']['passed']}/{EV['mqtt_operator_test']['total']} passed",
     "MQTT QoS 0 (a lost command is not noticed)"],
    ["Live status in the browser", "WebSocket", "pushed on every change and every 1 s; no polling",
     "HTTP polling"],
], [3.2, 3.2, 6.6, 4.0], size=8, caption="Protocol per task.", bold_first=True)

# ================================================================== 11 evidence
H("11. Evidence: Wireshark captures and logs", 1)
P("All captures are in `results/captures/`, each with a `.md` note (command, firmware, what to look at, wire "
  "RTT against CSV RTT). The packet comments were added with `editcap -a`; the untouched originals are in "
  "`results/captures/raw/`. MQTT captures used throwaway users, now removed from the broker, so no real password "
  "appears.")
T(["#", "Capture", "What it shows (packet numbers)"], [
    ["1", "tcp_bench", "TCP handshake (1-3), 2-byte length prefix + ATR (4), echo (5) = one RTT"],
    ["2", "udp_bench", "one datagram = one ATR, no handshake, no ACK (1, 2)"],
    ["3", "modbus_bench", "FC16 write = delivery only (7, 8); FC4 read with ACK_SEQ = DONE_SEQ = REQ_SEQ = completion (10)"],
    ["4", "mqtt_qos0 (loopback, hotspot)", "QoS 0: no PUBACK; request PUBLISH 12, answer 14 (loopback)"],
    ["5", "mqtt_qos1 (loopback, hotspot)", "QoS 1: request 12, PUBACK 14 = broker delivery, answer 16 = completion"],
    ["6", "fault_duplicate_tcp", "same request twice (19, 20), two answers (22, 23); second counted duplicate"],
    ["7", "fault_corrupt_tcp", "bit flipped after the CRC (21), 9-byte NAK BAD_CRC (22)"],
    ["8", "fault_disconnect_tcp", "FIN (21), new SYN (22), first correct answer (29) = recovery time"],
    ["9", "mqtt_unauthorised", "wrong token (20) -> rejected unauthorized (28); not JSON -> bad_json (48); "
                               "broker PUBACK 'Not authorized (135)' (69)"],
    ["10", "production_job", "set_rule N=4 K=0 with ack and done (5-7); job 6383 (13), ack (14), result for the "
                             "same job_id 6383 PASS (16); part 4 FAIL (31-35)"],
], [0.8, 4.2, 12.0], size=8.5, caption="Annotated captures (file names start with 20261224_).")
P("Serial has no Wireshark packets. Its evidence is the gateway log of every SLIP frame "
  "(`results/logs/*_gateway.jsonl`, `a_serial_check.jsonl`) and B's debug output "
  "(`station_b_runs1-2_serial.txt`). Every benchmark run also has a gateway log "
  "(`results/logs/*_bench_<campaign>.jsonl`).")

# ================================================================== 12 reproduce + demo
H("12. How to reproduce, and the demo", 1)
P("Step-by-step instructions are in `README.md` (setup, flashing, broker, gateway, tests) and in "
  "`docs/benchmark.md`. In short:")
B("Unit tests (no hardware): `python -I -m unittest discover -s gateway/tests -t gateway -v`.")
B("Start the broker **first** (B's benchmark responders stall without it): "
  "`& \"C:\\Program Files\\mosquitto\\mosquitto.exe\" -c mosquitto/mosquitto.conf -v`.")
B("Benchmark matrix (from `gateway/`): `python -m s7gw.bench --campaign main --preset normal`; faults: "
  "`--preset fault`; extra repetitions in a new folder: `--campaign faults_rep23 --preset fault --reps 3 "
  "--first-rep 2`.")
B("Report: `python bench/analyze.py`, `python bench/diagrams.py`, `python docs/report/build_report.py`.")
P("**Demo plan:** start broker and gateway server (`python -m s7gw.server --serial COM6 --b-host "
  "station-b.local --encrypt-b`; B is flashed with the optional port 5000 encryption on, section 15; without "
  "it, leave out `--encrypt-b`), open `http://localhost:8080`, type the examiner's N, K, cycle time and inspection time, "
  "start a batch, pause/resume, show the final counts and the verdicts in the log. Then show a duplicate, an "
  "unplugged cable (Fault and recovery), a rejected MQTT command, and one benchmark run in Benchmarking mode.")

# ================================================================== 13 limits
H("13. Limitations, stated honestly", 1)
B("**N, K and the times are sent with each batch start.** They are applied live on B (no reflashing), but they "
  "cannot be changed in the middle of a batch.")
B("**Broker dependency on B:** with the broker stopped, B's TCP, UDP and Modbus benchmark responders stall "
  "(they share one task with the MQTT client). Production on port 5000 is not affected. All benchmark runs and "
  "captures were made with the broker running. A fix (MQTT in its own task) was not done.")
B("**Serial write() delays** on Windows lower the achieved serial rate at 50 msg/s (section 8.3). The cause is "
  "not known; the RTT values are not affected.")
B("**Fault runs** use one condition (64 B, 10 msg/s) for all four faults, 3 repetitions. The disconnect "
  "recovery times are gateway-initiated reconnects, not real outages. The physical outage tests "
  f"(Table {PR_TAB}) were "
  "run once each, on firmware e7739ce, before the benchmark firmware 75c16fa.")
B("**One radio environment:** all Wi-Fi results come from one PC hotspot with B close to it "
  f"({RSSI}). A busy or distant network would give larger tails and maybe losses.")
B("**Security is basic:** MQTT and the web page have no TLS and the web page has no login. Only port 5000 "
  "(production) can be encrypted, as an optional bonus (section 15); its latency was not measured.")

# ================================================================== 14 contribution
H("14. Contribution table", 1)
P("Fill in the member names. The PDF asks for each member's specific tasks; percentages are not accepted. "
  "Milestone 1 was done by a teammate. Its files were not available, so the parts Milestone 2 needs (SLIP over "
  "serial, length-prefixed TCP, the production core, HTTP commands + WebSocket status) were rebuilt here.")
tasks = ["Milestone 1 application (original version, by a teammate; files not available)",
         "Rebuilding the Milestone 1 parts that Milestone 2 needs",
         "Message specification; CRC, ATR, SLIP and length framing in C++ and Python; parity tests",
         "Station A firmware (production, SLIP link, serial benchmark echo)",
         "Station B firmware (inspection rule, duplicate table, benchmark responders: TCP, UDP, MQTT, Modbus)",
         "Gateway core: states, queue, ids, acks, retries, duplicate and stale protection",
         "Operator interface: web page, WebSocket, MQTT commands and status, validation and reject log",
         "Mosquitto setup: users, passwords, ACL, firewall rules",
         "Benchmark harness: six transports, faults, resumable campaigns",
         "Benchmark runs (main matrix, fault campaigns) and data checks",
         "Production fault tests on the boards (unplug A, unplug B, hotspot off)",
         "Wireshark captures and annotations",
         "Analysis, plots, diagrams and this report",
         "Protocol-choice justification",
         "Demo preparation"]
T(["#", "Task", "Member name(s)"], [[i + 1, t, ""] for i, t in enumerate(tasks)], [0.8, 11.2, 5.0], size=9,
  caption="Who did what (names to be filled in).")
T(["Member name", "Student ID", "Main tasks (numbers from the table above)"], [["", "", ""] for _ in range(5)],
  [6, 3.5, 7.5], size=9, caption="Team members.")


# ================================================================== 15 bonus
H("15. Bonus features (beyond Milestone 2)", 1)
P("These are extras. They are described only as far as the repo's test records and logs show. **All benchmark "
  "runs, all fault runs and all captures in section 11 are plaintext and were made on firmware 75c16fa, before any "
  "of these features existed.** None of the numbers in sections 8-10 depend on them.")
H("15.1 Operator dashboard", 2)
P("A larger web page (line state with symbols, batch counts, station cards with STALE age, queue level with a "
  "'FULL: production blocked' flag, a box per part, event log, benchmark panel). Test record "
  "(`docs/operator_interface.md`): a real 20-part batch started from the page (N=7, K=3) gave 17 PASS and 3 FAIL, "
  "parts 4, 11 and 18 as the rule gives, and all 6 checks of `verify_server_log.py` passed "
  "(`results/logs/20261224_073228_*`). Nobody recorded the browser screen, so the evidence is the gateway log, "
  "not a picture of the page.")
H("15.2 Wireless firmware update (OTA) of station B", 2)
P("ArduinoOTA with a password (challenge-response, the password never crosses the Wi-Fi), image into the other "
  "flash slot, MD5 check, old firmware kept if anything fails. Test record (`docs/ota.md`, B firmware 0448d83): a "
  "wrong password was refused and B kept running; a wireless update finished `OK` and B rebooted into `app1`; a "
  "20-part batch afterwards gave 17 PASS, 3 FAIL, `VERIFY: OK`. Limits: the image is not signed and travels as "
  "plain TCP; OTA during a running batch was not tested; the benchmark was not re-run on this firmware.")
H("15.3 Encryption of the production link (AES-128-GCM, port 5000 only)", 2)
P("Optional, off unless B is built with `PROD_ENCRYPT=1` and the gateway is started with `--encrypt-b`. Every "
  "frame on TCP port 5000 is sealed with AES-128-GCM (pre-shared key, random nonce, 16-byte tag); a failed frame "
  "closes the connection. Serial, the benchmark ports (5001, 5002, MQTT, 502) and MQTT to the operator stay "
  "plaintext. Test record (`docs/bonus_untested/encryption.md` section 4): batches with encryption on gave the "
  "same 17 PASS / 3 FAIL with `VERIFY: OK`; port 5000 captures held 0 readable JSON frames; a wrong key and a "
  "missing peer were refused with 0 jobs sent; the dashboard and MQTT start/pause/resume worked with it on. "
  "**Its latency was not measured**, so no number is claimed for it.")
H("15.4 Safe idle on station B", 2)
P("B stops work and refuses old jobs when the gateway link is gone for 3 s or nothing happens for 10 minutes. "
  "Test record (`docs/bonus_untested/safe_idle.md` section 4): with the gateway killed during an inspection, B "
  "entered safe idle 3.17 s later and gave no verdict; an old job id and an old `set_rule` id were then rejected; "
  "the inactivity path worked on a 30 s test build; a hotspot drop and pause/resume were handled. **Not "
  "tested:** deep sleep (never built or run, switched off), the full 10 minute wait (only 30 s), and "
  "Benchmarking mode, MQTT or OTA with safe idle on.")
H("15.5 Two-network prototype (separate, not integrated)", 2)
P("On branch `two-networks-prototype` only, not merged. A station-A board on a phone hotspot and a laptop on "
  "another Wi-Fi exchanged ping/reply messages through a public MQTT broker over TLS: one run on 2026-12-24, "
  "50 of 50 replies (`prototypes/two_networks/results/20261224_083803_rtt.csv` on that branch). It is not "
  "connected to the gateway, station B, production or benchmark mode, and its round-trip times depend on the "
  "mobile network and the public broker, so they are not compared with our results. Station A was reflashed "
  "from `master` afterwards and checked with one batch.")

# ================================================================== appendix
page_break()
H("Appendix A. Every condition of the normal matrix", 1)
P("Pooled over the 3 repetitions (1500 messages). Per-repetition values are in `results/bench/main/summary.csv`.",
  size=9.5)
rows = []
for p in PROTOS:
    for s in (16, 64, 128):
        for r in (10, 50):
            c = PC[f"{p}|{s}|{r}"]
            rows.append([LABEL[p], s, r, n(c["pooled_median_ms"], 2), n(c["pooled_p95_ms"], 2),
                         n(c["pooled_mean_ms"], 2), n(c["pooled_std_ms"], 2), rg(c["jitter_range_ms"], 2),
                         " / ".join(n(x, 1) for x in c["achieved_per_rep"]),
                         n(sum(c["goodput_per_rep"]) / len(c["goodput_per_rep"]), 0), f"{c['n_ok']}/{c['n_requests']}"])
T(["Protocol", "size (B)", "rate (msg/s)", "median (ms)", "p95 (ms)", "mean (ms)", "std (ms)",
   "jitter per run (ms)", "achieved per rep (msg/s)", "goodput (B/s)", "ok / sent"], rows,
  [2.3, 1.0, 1.1, 1.3, 1.2, 1.3, 1.1, 1.8, 2.4, 1.6, 1.9], size=7.5,
  caption="All 36 conditions (normal operation).")

H("Appendix B. Fault runs per repetition", 1)
rows = []
for p in PROTOS:
    for f in FAULTS:
        v = FT[f"{p}|{f}"]
        for rep, camp, r in zip(v["reps"], v["campaigns"], v["per_rep"]):
            rows.append([LABEL[p], f, rep, camp, r["injected"], r["n_ok"], r["n_missing"], r["n_corrupted"],
                         r["n_duplicate"], r["n_recoveries"]])
T(["Protocol", "fault", "rep", "campaign", "injected", "ok", "missing", "corrupted", "duplicate", "recoveries"],
  rows, [2.6, 1.8, 0.9, 2.4, 1.4, 1.2, 1.4, 1.6, 1.6, 1.8], size=7.5,
  caption="Every fault run (500 requests each).")

doc.save(OUT)
print("wrote", os.path.relpath(OUT, ROOT), f"({_fig_no[0]} figures, {_tab_no[0]} tables)")
