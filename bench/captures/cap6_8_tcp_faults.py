"""Captures 6-8: TCP benchmark with a controlled fault (duplicate, corrupt after CRC, disconnect)."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import capture_tools as ct

B = "192.168.137.132"
RUNS = [("duplicate", "cap_dup", "20261224_fault_duplicate_tcp.raw.pcapng"),
        ("corrupt", "cap_corrupt", "20261224_fault_corrupt_tcp.raw.pcapng"),
        ("disconnect", "cap_disc", "20261224_fault_disconnect_tcp.raw.pcapng")]


def capture():
    for fault, campaign, raw in RUNS:
        rc = ct.run_capture(
            [(ct.HOTSPOT, f"host {B} and tcp port 5001", raw)],
            [sys.executable, "-m", "s7gw.bench", "--campaign", campaign, "--protocols", "tcp", "--sizes", "64",
             "--rates", "10", "--reps", "1", "--count", "20", "--faults", fault, "--fault-first", "5",
             "--fault-every", "7"],
            cwd=os.path.join(ct.ROOT, "gateway"))
        print(fault, "bench exit code", rc)


def pkts(raw):
    """one dict per TCP packet: n, t, gw (from the gateway?), flags, len, stream, and for ATR packets seq / payload check."""
    out = ct._tshark(raw, "tcp", ("frame.number", "frame.time_relative", "ip.src", "tcp.flags.str", "tcp.len",
                                  "tcp.payload", "tcp.stream"))
    res = []
    for l in out.splitlines():
        a = l.split("\t")
        if len(a) < 7:
            continue
        d = dict(n=int(a[0]), t=float(a[1]), gw=a[2].endswith(".1"), flags=a[3], len=int(a[4]), stream=int(a[6]),
                 seq=None, nak=False, bad=None)
        if d["len"] > 0 and a[5]:
            b = bytes.fromhex(a[5].replace(":", ""))
            r = b[2:2 + int.from_bytes(b[:2], "big")]
            if len(r) == 9:
                d["nak"], d["seq"] = True, int.from_bytes(r[2:6], "big")
                d["nak_status"] = r[8]
            elif len(r) >= 10:
                seq, pl = int.from_bytes(r[2:6], "big"), int.from_bytes(r[6:8], "big")
                d["seq"] = seq
                for i, v in enumerate(r[8:8 + pl]):
                    if v != (seq + i) % 256:
                        d["bad"] = (i, v, (seq + i) % 256)
                        break
        res.append(d)
    return res


def annotate():
    for fault, campaign, rawname in RUNS:
        raw = os.path.join(ct.RAWDIR, rawname)
        out = os.path.join(ct.CAPDIR, rawname.replace(".raw", ""))
        P = pkts(raw)
        data = [p for p in P if p["len"] > 0]
        c = []
        syn = next(p for p in P if "S" in p["flags"] and "A" not in p["flags"])
        c.append((syn["n"], "TCP connection start (SYN) to B port 5001"))
        if fault == "duplicate":
            k = 0
            for i in range(len(data) - 1):
                a, b = data[i], data[i + 1]
                if a["gw"] and b["gw"] and a["seq"] == b["seq"]:
                    k += 1
                    ra = [p for p in data if not p["gw"] and p["seq"] == a["seq"]]
                    c += [(a["n"], f"FAULT {k}: request seq {a['seq']} (first copy, injected duplicate follows)"),
                          (b["n"], f"FAULT {k}: the SAME request seq {a['seq']} again (identical bytes, same seq): Req. VIII duplicate"),
                          (ra[0]["n"], f"B answers copy 1 of seq {a['seq']}"),
                          (ra[1]["n"], f"B answers copy 2 of seq {a['seq']}: the gateway counts this one as 'duplicate' and does not use it")]
        elif fault == "corrupt":
            for p in data:
                if p["gw"] and p["bad"]:
                    i, v, e = p["bad"]
                    nak = next(q for q in data if q["nak"] and q["n"] > p["n"])
                    c += [(p["n"], f"FAULT: request seq {p['seq']} with payload byte {i} = 0x{v:02x} instead of the expected (seq+i) mod 256 = 0x{e:02x} (bit flipped AFTER the CRC was computed)"),
                          (nak["n"], f"B's 9-byte NAK (+2-byte length = 11 data bytes), status 3 = BAD_CRC: B detected the corruption; the gateway counts 'corrupted'")]
        elif fault == "disconnect":
            fins = [p for p in P if p["gw"] and "F" in p["flags"] and p["stream"] != 1]
            k = 0
            for f in fins[:-1] if len(fins) > 3 else fins:
                nxt_syn = next((p for p in P if p["gw"] and "S" in p["flags"] and "A" not in p["flags"] and p["n"] > f["n"]), None)
                if nxt_syn is None:
                    continue
                k += 1
                synack = next(p for p in P if not p["gw"] and "S" in p["flags"] and "A" in p["flags"] and p["n"] > nxt_syn["n"])
                req = next(p for p in data if p["gw"] and p["n"] > synack["n"])
                ans = next(p for p in data if not p["gw"] and not p["nak"] and p["n"] > req["n"])
                c += [(f["n"], f"DISCONNECT {k}: gateway closes the connection (FIN), planned fault"),
                      (nxt_syn["n"], f"DISCONNECT {k}: gateway opens a NEW connection (SYN) {nxt_syn['t']-f['t']:.3f} s later"),
                      (req["n"], f"DISCONNECT {k}: first request on the new connection (seq {req['seq']})"),
                      (ans["n"], f"DISCONNECT {k}: first correct answer after the reconnect, {ans['t']-f['t']:.4f} s after the FIN = recovery on the wire (the CSV recovery_s is timed in Python from the close)")]
        ct.annotate(raw, out, c, f"S7 capture {'6 7 8'.split()[[r[0] for r in RUNS].index(fault)]} fault_{fault}_tcp; firmware station_b 75c16fa; campaign {campaign}")
        print(fault, "frames", [x[0] for x in c], "same packets as raw:", ct.check_same_packets(raw, out))


if __name__ == "__main__":
    annotate() if len(sys.argv) > 1 and sys.argv[1] == "annotate" else capture()
