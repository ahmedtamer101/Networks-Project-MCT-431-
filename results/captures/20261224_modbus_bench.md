# Capture 3: modbus_bench

- Date: 2026-12-24, capture about 05:48 (local).
- Firmware: station_b `75c16fa`. Gateway commit recorded in the CSV: `75ce732`.
- Interface: Local Area Connection* 10 (192.168.137.1, hotspot). B_IP = 192.168.137.132.
- Capture filter: `host 192.168.137.132 and tcp port 502`
- Broker: running during the capture.
- Command (from `gateway`): `python -m s7gw.bench --campaign cap_modbus --protocols modbus --sizes 64 --rates 10 --reps 1 --count 20`
- CSV of this run: `results/bench/cap_modbus/` (evidence only, not part of `main`). Result: 20/20 ok, 0 missing, 0 duplicate, 10 msg/s achieved, RTT median 25.259 ms, p95 46.301 ms, `transactions_per_msg` = 2.
- File: `20261224_modbus_bench.pcapng`, 110 packets, 2.19 s. Packet comments are inside the file.

## What the capture shows (checked with tshark, Modbus decoded by Wireshark)
- Packets 1-2: SYN and SYN-ACK on port 502. No retransmissions, no resets.
- Packets 4-5: one FC4 read before the run (the gateway reads ACK_SEQ/DONE_SEQ first so its first REQ_SEQ is new, `docs/messages.md` section 10). B answers ACK_SEQ = DONE_SEQ = 11119.
- Then for each message: one FC16 write (20 writes) and one FC4 read (the 21st read is the pre-run read). 2 transactions per message, as the CSV says.
- Packet 7 (FC16 write, transaction 2): REQ_SEQ (holding register 0) = **11120**, then the request block with the ATR. Packet 8: B's write response = write accepted = **delivery only**.
- Packet 10 (FC4 read response, transaction 3), input registers: ACK_SEQ (0) = **11120**, ACK_STATUS (1) = 1 accepted, REJECT_REASON (2) = 0, DONE_SEQ (3) = **11120**. So ACK_SEQ = DONE_SEQ = REQ_SEQ (11120): **completion**, in the first read after the write. DONE_ID, DONE_PART_ID and VERDICT are 0 because a benchmark record is not a job.
- The next message uses REQ_SEQ 11121 (packets 12-15), then 11122: each sequence number is new.
- Packet comments: 7 "write = delivery only, not completion", 8 "B received the write", 10 "read response: ACK_SEQ and DONE_SEQ match REQ_SEQ = completion".

## RTT from the wire compared with the CSV
First message: write sent at 0.2470 s (packet 7), completing read answer at 0.2827 s (packet 10): 35.7 ms on the wire. The CSV (`cap_modbus`) says seq 0 RTT = 36.0344 ms (gateway `time.perf_counter`). Close but not equal, as expected. The CSV is the only source for results.
