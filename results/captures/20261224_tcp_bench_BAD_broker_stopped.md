# Capture 1, first attempt: BAD RUN (broker was stopped). Kept as evidence only.

Cause found afterwards: the Mosquitto broker was not running, so B's responders stalled about 3 s at a time (`docs/benchmark.md` section 8, known limitation). Use `20261224_tcp_bench.pcapng` for capture 1 instead.

# Capture 1: tcp_bench (first attempt)

- Date: 2026-12-24, capture start about 05:11 (local).
- Firmware: station_b `75c16fa`. Gateway: `540e1bf` (as recorded in the CSV).
- Interface: Local Area Connection* 10 (192.168.137.1, hotspot). B_IP = 192.168.137.132.
- Capture filter: `host 192.168.137.132 and tcp port 5001`
- Command (from `gateway`): `python -m s7gw.bench --campaign cap_tcp --protocols tcp --sizes 64 --rates 10 --reps 1 --count 20`
- CSV for this run: `results/bench/cap_tcp/` (evidence only, not part of the `main` campaign).
- File: `20261224_tcp_bench_BAD_broker_stopped.pcapng`, 70 packets, 19.2 s. Packet comments are inside the file.

## What I expected
SYN, SYN-ACK, ACK, then 20 request/echo pairs 100 ms apart (76 data bytes each: 2-byte length + 74-byte ATR), then FIN.

## What the capture really shows
- Connection set-up and the 76-byte requests with 2-byte length prefix (`004a`), ATR test_id 0x00ca, seq 0, payload_len 0x0040, payload 00 01 02 ..., CRC: as expected.
- This run was NOT healthy: only 3 of 20 answers were ok in time (CSV: n_ok 3, n_late 17, achieved 1.09 msg/s, RTT median 304.8 ms). Requests go out about 1 s apart (the 1000 ms deadline) and B's echoes arrive late, several at once (for example 3 echoes at 3.616 s, 3 at 6.63 s). Packet 5 is a TCP retransmission of the first request (B had not ACKed after 0.22 s).
- So this capture shows a stalled B (broker stopped). The cause (broker stopped) was found later; see the top of this note. Do not use this run for any comparison. The healthy numbers are in `results/bench/main/`.
