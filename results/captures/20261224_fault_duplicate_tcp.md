# Capture 6: fault_duplicate_tcp
- Date: 2026-12-24, about 06:16 (local). Taken with `bench/captures/cap6_8_tcp_faults.py` (dumpcap); packet comments added with editcap (`python bench/captures/cap6_8_tcp_faults.py annotate`). The untouched capture is in `raw/`; the annotated file holds the same packets (checked: same count, same bytes).
- Interface Local Area Connection* 10 (hotspot), capture filter `host 192.168.137.132 and tcp port 5001`. Broker running. Firmware station_b `75c16fa`; gateway commit in the CSV `75ce732-dirty` (uncommitted capture tools at that time).
- Command (from `gateway`): `python -m s7gw.bench --campaign cap_dup --protocols tcp --sizes 64 --rates 10 --reps 1 --count 20 --faults duplicate --fault-first 5 --fault-every 7`
- CSV: `results/bench/cap_dup/`: test_id 215, 20/20 ok, **3 duplicates detected** (seq 5, 12, 19), 0 missing, 0 corrupted, RTT median 12.897 ms.
- File: `20261224_fault_duplicate_tcp.pcapng`, 75 packets, 2.6 s. No retransmissions or resets.

## What the capture shows
- For seq 5, 12 and 19 the gateway sends the **same request twice** back to back (packets 19+20, 43+44, 68+69; identical bytes, same seq). B's TCP responder is a plain echo, so it answers **both** copies (22+23, 46+47, 71+72).
- The gateway uses the first answer and counts the second as `duplicate` (CSV rows `duplicate`). It is never used as a result, so goodput is not inflated.
- Note: for TCP the duplicate-prevention (executing once) is not tested here, because the benchmark echo has nothing to execute. The production path does the `job_id` duplicate check (Req. VIII, `bench/b_dup_stale_test.py`), and Modbus ignores a repeated REQ_SEQ (capture 3 / benchmark section 9).
