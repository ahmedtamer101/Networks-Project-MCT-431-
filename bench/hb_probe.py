"""Connect to B's production port 5000, record when each heartbeat arrives (gateway perf_counter)."""
import socket, struct, sys, time, json
host, secs = sys.argv[1], float(sys.argv[2])
s = socket.create_connection((host, 5000), timeout=5)
s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
s.settimeout(0.05)
t0 = time.perf_counter(); buf = b""; last = None; gaps = []
while time.perf_counter() - t0 < secs:
    try:
        d = s.recv(4096)
        if not d: print("closed by B"); break
        buf += d
    except socket.timeout:
        continue
    while len(buf) >= 2:
        n = struct.unpack(">H", buf[:2])[0]
        if len(buf) < 2 + n: break
        m = json.loads(buf[2:2+n]); buf = buf[2+n:]
        t = time.perf_counter() - t0
        if m.get("type") == "hb":
            gaps.append(t - last if last is not None else 0.0); last = t
            print(f"hb seq={m.get('seq')} t={t:7.3f}s gap={gaps[-1]:.3f}s")
g = gaps[1:]
print(f"heartbeats={len(gaps)} max_gap={max(g):.3f}s (expected about 1.000 s)" if g else "no heartbeats")
