# Production link: A and B to the gateway (setup, run, policies)

Message formats are in `docs/messages.md` (sections 3, 4, 5, 6, 7, 8). This file is only how to set up and run it.

**Milestone 2 decision:** the B <-> gateway production link stays on this custom TCP link. It was chosen after benchmarking it against MQTT QoS 1 and Modbus TCP (and UDP); the data and the argument are in `docs/report/MCT431_M2_Report.docx`, section 10. A and B never talk directly: a part goes A -> gateway queue -> B (the PDF allows "via gateway", so no ESP-NOW or BLE is used).

## What talks to what
| Link | Medium | Framing | Who is server |
|---|---|---|---|
| A <-> gateway | USB cable, COM6, 115200 baud | SLIP | - (gateway opens the port) |
| B <-> gateway | Wi-Fi (Windows hotspot), TCP port 5000, TCP_NODELAY on, Wi-Fi power save off | 2-byte length prefix | B listens, gateway connects |

## One-time setup
1. **Hotspot.** Windows 11: Settings > Network & internet > Mobile hotspot. Turn it **On**. Set "Network band" to **2.4 GHz** (the ESP32 cannot use 5 GHz). Note the network name and password shown there.
2. **Wi-Fi secrets for B.** Open `firmware/station_b/include/secrets.h` in the editor and type your hotspot name and password between the quotes. Save. This file is git-ignored and is never committed. The committed template is `secrets.example.h`.
3. **Firewall.** Nothing to change for this link. The gateway makes an *outgoing* TCP connection to B, and Windows allows outgoing connections by default. (Mosquitto on port 1883 and the web page on 8080 do need an *incoming* rule: see `docs/operator_interface.md`.)
4. Python packages: `pip install pyserial` (already installed).

## Flash
```
cd firmware/station_a ; pio run -t upload      # A on COM6
cd firmware/station_b ; pio run -t upload      # B on COM5
```
Check the ports first with `pio device list` (Windows can renumber them).

## Run the operator web page + MQTT instead
See `docs/operator_interface.md` (`python -m s7gw.server`). The command below is the older one-batch command-line runner; both use the same gateway core.

## Run one batch (from the repo root)
```
cd gateway
python -m s7gw --serial COM6 --b-host station-b.local --target 20 --cycle-ms 500 --inspect-ms 300 --N 7 --K 3
```
`--b-host`: B prints its IP on its serial port at boot and is also reachable as `station-b.local`. If the name does not resolve, pass the IP (hotspot addresses look like `192.168.137.x`).
Test options: `--pause-at 5 --resume-after 3` (pause then resume), `--queue-cap 2` with `--cycle-ms 50 --inspect-ms 1000` (production faster than inspection: exercises the full queue).
Every message goes to `results/logs/<time>_gateway.jsonl`. Check a run with `python bench/verify_run.py <that file>`.

## Policies
Full-queue policy (block production), the four states, the safe state (Fault), stale and duplicate handling, with measured recovery times: **`docs/policies.md`**.
Short version: a full queue makes A hold its part and ask again (nothing lost). Any disconnection, missing ack/result, reboot or wrong result means Fault: nothing more is counted, and the operator's `stop` returns to Idle. The verdict is computed only on B.

## Hardware tests (production mode)
Run from the repo root with the gateway **not** running. B's USB must be plugged into this PC, so its debug text goes into the same log.
| Command | What you do | What it checks |
|---|---|---|
| `python bench/prod_fault_test.py --scenario pause` | nothing | pause/resume: A makes no part, B gets no job, queue kept, batch completes |
| `python bench/b_dup_stale_test.py` | nothing | duplicate and stale jobs/commands sent to B over TCP (9 checks) |
| `python bench/prod_fault_test.py --scenario unplug_a` | after `>>> READY`: unplug A's USB, wait ~10 s, plug it back in | Fault, reconnect, operator stop, 5-part recovery batch, times |
| `python bench/prod_fault_test.py --scenario unplug_b` | same with B's USB | same |
| `python bench/prod_fault_test.py --scenario wifi` | after `>>> READY`: Mobile hotspot Off, wait ~10 s, On | same |
Each run writes `results/logs/<time>_<name>.jsonl` and `..._summary.json`. Fault tests add a row to `results/production_recovery.csv`.

## Hardware test record (2026-12-24, real boards, hotspot Wi-Fi)
Logs are in `results/logs/`. Rule values were chosen by us for testing; the examiner gives the real N, K at the demo.
| Run | Settings | Result | Evidence |
|---|---|---|---|
| run1_normal | 20 parts, cycle 500 ms, inspect 300 ms, N=7 K=3, queue 16 | 17 PASS, 3 FAIL (parts 4, 11, 18), 0 resends, queue never full | `run1_normal_gateway.jsonl`, `station_b_runs1-2_serial.txt`; `bench/verify_run.py` = OK |
| run2_queuefull | 12 parts, cycle 50 ms, inspect 1000 ms, N=5 K=1, queue 2 | 10 PASS, 2 FAIL (parts 4, 9); production blocked 38 times by `queue_full`, no part lost | `run2_queuefull_gateway.jsonl`; verify = OK |
| A alone | `bench/a_serial_check.py` | 10 of 10 checks pass | `a_serial_check.jsonl` |
| pause | 20 parts, cycle 300 ms, inspect 600 ms, paused 5 s | 6/6 checks pass, twice | `20261224_010340_prod_pause*`, `20261224_011111_prod_pause*` |
| dup/stale on B | 9 checks, 3 runs | 9/9 each run | `*_b_dup_stale*` |
| unplug A / unplug B / hotspot off | long batch, interrupted by hand | Fault each time, recovery batch 5/5 each time; times in `docs/policies.md` section 4 | `*_prod_unplug_a*`, `*_prod_unplug_b*`, `*_prod_wifi*`, `results/production_recovery.csv` |
