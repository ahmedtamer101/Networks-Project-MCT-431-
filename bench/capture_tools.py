"""Tools to take, annotate and check Wireshark captures from the command line (docs/wireshark_captures.md).

  run_capture()   start dumpcap on one or more interfaces, run a test command, stop dumpcap.
                  Raw captures go to results/captures/raw/ and are never edited.
  annotate()      editcap -a: write a copy of a raw capture with packet comments. The packets are not
                  changed; check_same_packets() proves it (same number of packets, same bytes).
  frames()        frame numbers matching a Wireshark display filter (to choose what to comment).
  scan_secrets()  looks for every real password / token of this project inside files. It prints only
                  yes/no, never a secret.
Nothing here writes to a results CSV."""
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WS = r"C:\Program Files\Wireshark"
DUMPCAP, TSHARK, EDITCAP, CAPINFOS = (os.path.join(WS, n + ".exe") for n in ("dumpcap", "tshark", "editcap", "capinfos"))
CAPDIR = os.path.join(ROOT, "results", "captures")
RAWDIR = os.path.join(CAPDIR, "raw")
HOTSPOT = "Local Area Connection* 10"      # 192.168.137.1
LOOPBACK = r"\Device\NPF_Loopback"          # "Adapter for loopback traffic capture"


def run_capture(captures, cmd, cwd, env=None, lead=2.5, tail=2.0, max_s=120):
    """captures: list of (interface, capture_filter, raw_file_name). cmd: list, run in cwd.
    Returns the exit code of cmd."""
    os.makedirs(RAWDIR, exist_ok=True)
    procs = []
    for iface, flt, name in captures:
        out = os.path.join(RAWDIR, name)
        if os.path.exists(out):
            os.remove(out)
        p = subprocess.Popen([DUMPCAP, "-q", "-i", iface, "-f", flt, "-w", out, "-a", f"duration:{max_s}"],
                             creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        procs.append((p, out))
    time.sleep(lead)
    for p, out in procs:
        if p.poll() is not None:
            raise RuntimeError(f"dumpcap stopped at once: {p.stderr.read().decode(errors='replace')[:300]}")
    full_env = dict(os.environ)
    full_env.update(env or {})
    rc = subprocess.call(cmd, cwd=cwd, env=full_env)
    time.sleep(tail)
    for p, out in procs:
        if p.poll() is None:
            p.send_signal(signal.CTRL_BREAK_EVENT)   # dumpcap flushes and closes the file
    for p, out in procs:
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
    return rc


def _tshark(path, display_filter=None, fields=(), extra=()):
    c = [TSHARK, "-r", path]
    if display_filter:
        c += ["-Y", display_filter]
    if fields:
        c += ["-T", "fields"]
        for f in fields:
            c += ["-e", f]
    c += list(extra)
    r = subprocess.run(c, capture_output=True, text=True)
    return r.stdout


def frames(path, display_filter):
    """list of (frame number, relative time s) that match."""
    out = _tshark(path, display_filter, ("frame.number", "frame.time_relative"))
    res = []
    for line in out.splitlines():
        a = line.split("\t")
        if len(a) == 2 and a[0].isdigit():
            res.append((int(a[0]), float(a[1])))
    return res


def count(path, display_filter=None):
    return len(_tshark(path, display_filter, ("frame.number",)).split())


def annotate(raw, out, comments, note):
    """comments: list of (frame number, text). Writes `out` = `raw` + packet comments + a file comment."""
    c = [EDITCAP, "--capture-comment", note]
    for n, text in sorted(comments):
        c += ["-a", f"{n}:{text}"]
    c += [raw, out]
    r = subprocess.run(c, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr)


def hex_digest(path):
    """one digest over every packet's summary line (time, addresses) and all its bytes (tshark -x).
    Packet comments are not part of this output, so raw and annotated copies must give the same digest."""
    return hashlib.md5(_tshark(path, None, (), ("-x",)).encode()).hexdigest()


def check_same_packets(raw, out):
    return count(raw) == count(out) and hex_digest(raw) == hex_digest(out)


def _secret_values():
    """{label: value}. Labels say what kind of secret it is; values are never printed."""
    vals = {}
    p = os.path.join(ROOT, "gateway", "secrets.json")
    if os.path.exists(p):
        d = json.load(open(p, encoding="utf-8"))
        for u, v in d.get("mqtt", {}).get("users", {}).items():
            vals[f"mqtt password of {u}"] = v
        if d.get("token"):
            vals["operator command token"] = d["token"]
    for st in ("station_a", "station_b"):
        h = os.path.join(ROOT, "firmware", st, "include", "secrets.h")
        if os.path.exists(h):
            txt = open(h, encoding="utf-8", errors="replace").read()
            # only values defined under a name that says it is secret (PASS, SECRET, TOKEN, KEY, SSID)
            for m in re.finditer(r'#define\s+(\w*(?:PASS|SECRET|TOKEN|KEY|SSID)\w*)\s+"([^"]{4,})"', txt, re.I):
                vals[f"{st} secrets.h {m.group(1)}"] = m.group(2)
    return {k: v for k, v in vals.items() if v}


def scan_secrets(paths):
    """{path: [labels of the real secrets found inside]}. Prints nothing secret."""
    vals = _secret_values()
    res = {}
    for p in paths:
        b = open(p, "rb").read()
        res[p] = [k for k, v in vals.items() if v.encode() in b]
    return res, len(vals)


if __name__ == "__main__":
    # python bench/capture_tools.py scan <file> [<file> ...]
    if len(sys.argv) > 2 and sys.argv[1] == "scan":
        res, n = scan_secrets(sys.argv[2:])
        for p, bad in res.items():
            print(("REAL SECRET FOUND (" + ", ".join(bad) + ")  " if bad else "clean              ") + os.path.basename(p))
        print(f"(checked against {n} secret values; none printed)")
        sys.exit(1 if any(res.values()) else 0)
