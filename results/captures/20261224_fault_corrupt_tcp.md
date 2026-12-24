# Capture 7: fault_corrupt_tcp
- Date: 2026-12-24, about 06:16 (local). Taken with `bench/captures/cap6_8_tcp_faults.py` (dumpcap); packet comments added with editcap (`python bench/captures/cap6_8_tcp_faults.py annotate`). The untouched capture is in `raw/`; the annotated file holds the same packets (checked: same count, same bytes).
- Interface Local Area Connection* 10 (hotspot), capture filter `host 192.168.137.132 and tcp port 5001`. Broker running. Firmware station_b `75c16fa`; gateway commit in the CSV `75ce732-dirty` (uncommitted capture tools at that time).
- Command (from `gateway`): same as capture 6 with `--campaign cap_corrupt --faults corrupt`.
- CSV: `results/bench/cap_corrupt/`: test_id 216, **17/20 ok, 3 corrupted** (seq 5, 12, 19; `nak_status` BAD_CRC), 0 missing, 0 duplicate.
- File: `20261224_fault_corrupt_tcp.pcapng`, 68 packets, 2.6 s. No retransmissions or resets.

## What the capture shows
- The three bad requests (packets 21, 42, 64) are 76 data bytes like every other request, but payload byte 32 differs from the expected `(seq + i) mod 256` (for seq 5: 0x24 instead of 0x25). The bit was flipped **after** the CRC was computed, so the CRC no longer matches.
- B answers each one with a **9-byte NAK** (2-byte length + 9 = 11 data bytes; packets 22, 43, 65) whose status byte is 3 = `BAD_CRC` (raw: `00d8 00000005 03 97ae`). The next requests (seq 6 ...) are normal 76-byte echoes: B stays in sync.
- The gateway counts these as `corrupted`, not as `ok`.
