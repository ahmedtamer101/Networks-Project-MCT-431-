"""Split a port-5000 capture into length frames and look for readable JSON:  python bench/check_crypto_capture.py FILE.pcapng"""
import json
import subprocess
import sys

out = subprocess.run([r"C:\Program Files\Wireshark\tshark.exe", "-r", sys.argv[1], "-Y", "tcp.port==5000 && tcp.len>0",
                      "-T", "fields", "-e", "tcp.stream", "-e", "tcp.srcport", "-e", "tcp.seq", "-e", "tcp.payload"],
                     capture_output=True, text=True, check=True).stdout
segs = {}
for line in out.splitlines():
    stream, port, seq, payload = line.split("\t")
    segs.setdefault((int(stream), int(port)), {})[int(seq)] = bytes.fromhex(payload.replace(":", ""))  # drops retransmits
MARKERS = [b'"type"', b'"v":1', b"job_id", b"part_id", b"verdict", b"set_rule", b"cmd_id", b"station_b", b"PASS", b"FAIL"]
total = hellos = readable = other = leftover = 0
hits = 0
for (stream, port), d in sorted(segs.items()):
    data = b"".join(d[k] for k in sorted(d))
    hits += sum(data.count(m) for m in MARKERS)
    i = 0
    while i + 2 <= len(data):
        n = int.from_bytes(data[i:i + 2], "big")
        body = data[i + 2:i + 2 + n]
        if n == 0 or len(body) < n:
            break
        i += 2 + n
        total += 1
        if n == 12 and body[:4] == b"S7E1":
            hellos += 1
            continue
        try:
            json.loads(body.decode("utf-8"))
            readable += 1
        except ValueError:
            other += 1
    leftover += len(data) - i
    print(f"stream {stream} from {'B' if port == 5000 else 'gateway'}: {len(data)} bytes")
print(f"frames={total} hello={hellos} readable_json={readable} not_json={other} unparsed_bytes={leftover} marker_hits={hits}")
