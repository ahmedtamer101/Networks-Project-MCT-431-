# MCT 431 Industrial Networks, Fall 2026: Production and Inspection Network

Two ESP32 boards and a gateway PC form a small production line:

- **ESP32 A** (production station) makes virtual parts and sends them to the gateway over a **USB cable** (SLIP framing).
- **ESP32 B** (inspection station) gets each part as a job over **Wi-Fi / TCP** and returns PASS or FAIL with the rule `(part_id + K) mod N == 0 -> reject`. N and K are sent to B at run time. Only B computes the verdict.
- The **gateway** (this Windows PC, Python asyncio) keeps the queue, tracks the devices, serves the operator page (HTTP + WebSocket) and MQTT, and runs the benchmark of six protocols.
- A and B never talk directly: a part goes A -> gateway queue -> B.

The project brief is [docs/MCT431 Project Fall 26.pdf](docs/MCT431%20Project%20Fall%2026.pdf). **The Milestone 2 report is [docs/report/MCT431_M2_Report.docx](docs/report/MCT431_M2_Report.docx)**: architecture, states, messages, benchmark results with plots, fault tests, the protocol choice, and the contribution table.

## What you need

| Item | Version used |
|---|---|
| Windows 11 PC with Wi-Fi (mobile hotspot on 2.4 GHz) | |
| 2 x ESP32 dev boards (A on COM6, B on COM5; check with `pio device list`) | ESP32-D0WD-V3 |
| PlatformIO (Arduino framework) | |
| Python | 3.14 |
| Python packages | `python -m pip install pyserial aiohttp paho-mqtt pymodbus cryptography` (3.5, 3.14.5, 2.2.0, 3.17.0, 50.0.1) |
| For the report only | `python -m pip install matplotlib python-docx` (3.11.2, 1.2.0) |
| Mosquitto (already at `C:\Program Files\mosquitto`, not on PATH) | 2.1.4 |
| Wireshark (for captures only) | |

## Folder layout

| Folder | Contents |
|---|---|
| `firmware/station_a`, `firmware/station_b` | PlatformIO projects. Wi-Fi/MQTT secrets in a git-ignored `include/secrets.h` (template `secrets.example.h`) |
| `firmware/lib/s7proto` | shared C++: CRC-16, ATR, SLIP, length framing, id table |
| `gateway/s7gw` | gateway: core (states, queue, ids, retries), links, web page, MQTT, benchmark harness (`s7gw/bench`) |
| `gateway/s7proto` | the same protocol code in Python (byte-identical, tested) |
| `gateway/tests` | unit tests (no hardware) |
| `bench/` | hardware test scripts, capture tools, `analyze.py` (plots), `diagrams.py` |
| `mosquitto/` | `mosquitto.conf`, `acl`, `make_users.py` (the password file is git-ignored) |
| `results/bench/<campaign>/` | raw benchmark CSVs (`runs/`) and `summary.csv` per campaign |
| `results/logs/`, `results/captures/` | gateway/serial logs and annotated Wireshark captures |
| `docs/` | message spec, policies, setup guides, report |

## One-time setup

1. **Hotspot:** Settings > Network & internet > Mobile hotspot: On, band 2.4 GHz.
2. **B's Wi-Fi secrets:** copy `firmware/station_b/include/secrets.example.h` to `secrets.h` and type the hotspot name and password. Never commit `secrets.h`.
3. **MQTT users and passwords** (nothing is printed), from the repo root:
   ```
   python mosquitto/make_users.py
   python mosquitto/make_users.py --add station_b
   ```
   This writes the git-ignored `mosquitto/passwd` and `gateway/secrets.json` and adds B's MQTT login to its `secrets.h`.
4. **Free port 1883 and open the firewall for the hotspot only** (Administrator PowerShell): see [docs/operator_interface.md](docs/operator_interface.md), section "One-time setup".
5. **Flash both boards** (from a committed state, so the heartbeats report a clean firmware commit):
   ```
   cd firmware/station_a ; pio run -t upload
   cd ../station_b ; pio run -t upload
   ```
6. **Encrypt the link to B** (used for the demo). From the repo root:
   ```
   python gateway/make_prod_key.py
   $env:PLATFORMIO_BUILD_FLAGS="-DPROD_ENCRYPT=1"; pio run -d firmware/station_b -t upload; Remove-Item Env:PLATFORMIO_BUILD_FLAGS
   ```
   The first command writes a key into the two git-ignored secrets files without printing it (it changes nothing if a key exists). Any later flash of B **without** that variable, USB or OTA, puts plaintext firmware back on it.

## Run it

Open PowerShell windows in the repo root.

1. **Broker first, every time** (B's benchmark responders stall while the broker is down):
   ```
   & "C:\Program Files\mosquitto\mosquitto.exe" -c mosquitto/mosquitto.conf -v
   ```
2. **Gateway server** (operator page + MQTT). This is the **demo command**, for B flashed with encryption (setup step 6):
   ```
   cd gateway
   python -m s7gw.server --serial COM6 --b-host station-b.local --encrypt-b
   ```
   Expected: `production link to B: ENCRYPTED (AES-128-GCM)`, `web page: http://localhost:8080`, `MQTT: connected ...`, `A connected (heartbeat OK)`, `B connected (heartbeat OK)`.
   The flag and B's firmware must match: with plaintext firmware on B, leave out `--encrypt-b`. If they differ, B never connects.
3. Open `http://localhost:8080`. Type batch size, cycle time, inspection time, N and K, and press **Start**. Switch to **Benchmarking** mode to run benchmarks from the page (this also works with `--encrypt-b`; the benchmark ports themselves stay plaintext).

**Safe idle on B** (on, [docs/bonus_untested/safe_idle.md](docs/bonus_untested/safe_idle.md)): after a network drop, or 10 minutes without work, B forgets N and K. The next **Start** sends them again. After a network drop during a batch, or a pause longer than 10 minutes, the gateway goes to Fault: press **Stop**, then **Start** a new batch.

Behaviour (states, full-queue policy, safe state): [docs/policies.md](docs/policies.md). Message formats, MQTT topics and the Modbus register map: [docs/messages.md](docs/messages.md).

## Tests

| What | Command (repo root) | Expected |
|---|---|---|
| Unit tests, no hardware (includes C++/Python parity, needs `g++`) | `python -I -m unittest discover -s gateway/tests -t gateway -v` | `OK` |
| MQTT security (broker + gateway server running) | `python bench\mqtt_operator_test.py` | `20/20 checks passed.` |
| Pause/resume on the boards (gateway server stopped) | `python bench/prod_fault_test.py --scenario pause` | all checks ok |
| Duplicate and stale jobs on B | `python bench/b_dup_stale_test.py` | 9/9 checks |
| Unplug A / unplug B / hotspot off | `python bench/prod_fault_test.py --scenario unplug_a` (or `unplug_b`, `wifi`) | Fault, recovery batch ok |
| Check a production log | `python bench/verify_run.py results/logs/<time>_gateway.jsonl` | `OK` |

`prod_fault_test.py` and `b_dup_stale_test.py` speak plaintext to B only: flash B **without** encryption to run them (they have not been run with safe idle on).

More in [docs/production_link.md](docs/production_link.md) and [docs/operator_interface.md](docs/operator_interface.md). The optional encryption and its test record: [docs/bonus_untested/encryption.md](docs/bonus_untested/encryption.md) (the folder name is historical).

## Benchmark

Gateway server **stopped**, broker **running**, B flashed **without** encryption (`python -m s7gw.bench` has no `--encrypt-b`; the published results were measured that way). From the `gateway` folder:

```
python -m s7gw.bench --campaign smoke_1 --preset smoke                              # quick check, ~20 s
python -m s7gw.bench --campaign main --preset normal                                # full matrix, 108 runs, ~1 h
python -m s7gw.bench --campaign faults --preset fault                               # 24 fault runs, rep 1
python -m s7gw.bench --campaign faults_rep23 --preset fault --reps 3 --first-rep 2  # fault reps 2 and 3
```

Running the same command again resumes a stopped campaign. A run is saved only when it has finished. Method, columns and file formats: [docs/benchmark.md](docs/benchmark.md).

## Report and plots

```
python bench/analyze.py           # numbers.json + 8 plots from the CSVs (docs/report/figures/)
python bench/diagrams.py          # architecture, state and sequence diagrams
python docs/report/build_report.py
```

Every number in the report is computed from `results/`. Open the `.docx` in Word and update the table of contents (right-click > Update Field) if you rebuild it.

## Evidence

| Evidence | Where |
|---|---|
| Benchmark raw data | `results/bench/main/` (normal, 108 runs), `results/bench/faults/` (faults rep 1), `results/bench/faults_rep23/` (faults reps 2-3) |
| Short evidence runs for the captures (not for comparison) | `results/bench/cap_*` |
| Wireshark captures (annotated, plus raw originals) | `results/captures/` and [docs/wireshark_captures.md](docs/wireshark_captures.md) |
| Production and security test logs | `results/logs/`, `results/production_recovery.csv` |

## Secrets

Never commit `secrets.h`, `gateway/secrets.json` or `mosquitto/passwd`: they are git-ignored and only `*.example` templates are committed. `python bench/capture_tools.py scan <files>` checks files for the real secrets without printing them.
