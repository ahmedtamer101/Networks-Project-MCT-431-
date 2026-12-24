# Capture 10: production_job (Req. III, VII)

- Date: 2026-12-24, about 06:19 (local). Taken with `bench/captures/cap10_production_job.py` (dumpcap, interface Local Area Connection* 10, filter `host 192.168.137.132`); comments added with editcap (`... annotate`). Raw copy in `raw/`; the annotated file has the same packets (checked).
- Gateway server running (log `results/logs/20261224_061806_gateway.jsonl`), started on this PC with `python -m s7gw.server --serial COM6 --b-host 192.168.137.132`; broker running. Firmware station_b and station_a `75c16fa`.
- The batch was started through the HTTP API `POST /api/start` (what the web page's Start button sends): target 10, cycle 300 ms, inspection 150 ms, **N=4, K=0**. Result: 10 produced, 10 inspected, **8 accepted, 2 rejected** (parts 4 and 8).
- `python bench/verify_server_log.py results/logs/20261224_061806_gateway.jsonl`: all checks ok (one result per job, every verdict matches (part_id + K) mod N == 0, B echoed N and K, counts add up, delivery/acceptance/completion once per job, no retries, no duplicates).
- File: `20261224_production_job.pcapng`, 75 packets, 6.1 s. Production link = TCP port 5000, length-prefixed JSON (docs/messages.md section 4/5). The only other traffic is B's MQTT keep-alive.

## What the capture shows
- **The rule is sent at run time** (Req. III): packet 5 `set_rule`, `cmd_id` 90, N=4, K=0; packet 6 B's `ack` (acceptance); packet 7 `done`, `result applied` (completion). Then `set_inspect_ms` 150 (packets 9-11).
- **Job and result with the same id** (Req. III, VII): for example packet 13 `job`, `job_id` 6383, `part_id` 1; packet 14 B's `ack` for `job_id` 6383 (acceptance); packet 16 `result` for `job_id` 6383, `part_id` 1, `verdict PASS`, with the N=4, K=0 B used (completion, 167 ms after the job: 150 ms inspection plus the network). The first FAIL: `job_id` 6386, `part_id` 4 (packets 31, 32, 35: (4 + 0) mod 4 == 0). The last: `job_id` 6392, `part_id` 10, PASS (packets 66, 68, 70).
- Delivery (the job's TCP segment arriving), acceptance (`ack`) and completion (`result`) are three separate packets with different meaning; the verdict is computed on B.
- Packet 1: a B heartbeat (every 1 s); the gateway uses these to detect a dead link or stale data (Req. IX).
