# Production link: A and B to the gateway (setup, run, policies)

Message formats are in `docs/messages.md` (sections 3, 4, 5, 6, 7, 8). This file is only how to set up and run it.

## What talks to what
| Link | Medium | Framing | Who is server |
|---|---|---|---|
| A <-> gateway | USB cable, COM6, 115200 baud | SLIP | - (gateway opens the port) |
| B <-> gateway | Wi-Fi (Windows hotspot), TCP port 5000, TCP_NODELAY on, Wi-Fi power save off | 2-byte length prefix | B listens, gateway connects |

## One-time setup
1. **Hotspot.** Windows 11: Settings > Network & internet > Mobile hotspot. Turn it **On**. Set "Network band" to **2.4 GHz** (the ESP32 cannot use 5 GHz). Note the network name and password shown there.
2. **Wi-Fi secrets for B.** Open `firmware/station_b/include/secrets.h` in the editor and type your hotspot name and password between the quotes. Save. This file is git-ignored and is never committed. The committed template is `secrets.example.h`.
3. **Firewall.** Nothing to change for this link. The gateway makes an *outgoing* TCP connection to B, and Windows allows outgoing connections by default. (When Mosquitto on port 1883 and the web page on 8080 are added later, those need an *incoming* rule; that step will be given then.)
4. Python packages: `pip install pyserial` (already installed).

## Flash
```
cd firmware/station_a ; pio run -t upload      # A on COM6
cd firmware/station_b ; pio run -t upload      # B on COM5
```
Check the ports first with `pio device list` (Windows can renumber them).

## Run one batch (from the repo root)
```
cd gateway
python -m s7gw --serial COM6 --b-host station-b.local --target 20 --cycle-ms 500 --inspect-ms 300 --N 7 --K 3
```
`--b-host`: B prints its IP on its serial port at boot and is also reachable as `station-b.local`. If the name does not resolve, pass the IP (hotspot addresses look like `192.168.137.x`).
Test options: `--pause-at 5 --resume-after 3` (pause then resume), `--queue-cap 2` with `--cycle-ms 50 --inspect-ms 1000` (production faster than inspection: exercises the full queue).
Every message goes to `results/logs/<time>_gateway.jsonl`. Check a run with `python bench/verify_run.py <that file>`.

## Policies (documented, as the project requires)
- **Full queue (Req. IV): block production.** The gateway queue holds 16 jobs. When it is full the gateway answers A's part with `rejected / queue_full`. A holds that same part (same `job_id`), waits 200 ms and asks again. No part is lost, none is counted as produced until accepted, and nothing is dropped.
- **Safe state (Req. IX): Fault.** No heartbeat from A or B for 3 s, a link error, no ack after 4 sends (1 s each), no result within `inspect_ms + 5 s`, a device reboot, or a result using the wrong N/K => Fault. The job stays "unfinished" (never counted), the gateway tells A to stop, and the operator must issue stop to return to Idle.
- **Stale data:** a result is only accepted if its `job_id` is currently outstanding and it arrives within the maximum age (10 s, or the completion deadline if longer). Anything else is logged and ignored.
- **Duplicates:** A and B each remember the last 32 ids; the same id again is acknowledged with `"dup":true` and not executed again. The gateway keeps its own counters on disk (`gateway/state/ids.json`) so a restart never reuses an id.
- **Verdict:** computed only on B. The gateway just counts the PASS/FAIL that B reports and checks that B echoes the N and K it was given.

## Hardware test record (2026-12-24, real boards, hotspot Wi-Fi)
Logs are in `results/logs/`. Rule values were chosen by us for testing; the examiner gives the real N, K at the demo.
| Run | Settings | Result | Evidence |
|---|---|---|---|
| run1_normal | 20 parts, cycle 500 ms, inspect 300 ms, N=7 K=3, queue 16 | 17 PASS, 3 FAIL (parts 4, 11, 18), 0 resends, queue never full | `run1_normal_gateway.jsonl`, `station_b_runs1-2_serial.txt`; `bench/verify_run.py` = OK |
| run2_queuefull | 12 parts, cycle 50 ms, inspect 1000 ms, N=5 K=1, queue 2 | 10 PASS, 2 FAIL (parts 4, 9); production blocked 38 times by `queue_full`, no part lost | `run2_queuefull_gateway.jsonl`; verify = OK |
| A alone | `bench/a_serial_check.py` | 10 of 10 checks pass | `a_serial_check.jsonl` |
Not yet tested on hardware: Fault on disconnect/unplug, pause/resume through the gateway, stale-result and duplicate-job injection on B.
