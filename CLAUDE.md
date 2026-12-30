# MCT 431 Industrial Networks, Fall 2026: Production & Inspection Network

Source of truth: `docs/MCT431 Project Fall 26.pdf`. If this file and the PDF disagree, the PDF wins.

## Who and what
- One developer, working alone, **beginner**. Explain steps simply, change one thing at a time, and say how to verify each step.
- Current focus: **Milestone 2**. Milestone 1 was done by a teammate and the files are not available. Rebuild **only the parts Milestone 2 needs** (see "Rebuilt from M1").
- Platform: Windows 11, PowerShell. Python 3.14.

## HARD RULES
1. **Never invent measurement results.** No fabricated, estimated or "typical" numbers in CSVs, plots, docs or the report. All results come from real runs; each CSV records the date, firmware commit, conditions and the *achieved* send rate. If a run has not been done, say so.
2. Never commit passwords, Wi-Fi SSID/password or the Mosquitto password file. Commit `*.example` templates only.
3. Keep the manufacturing simulation trivial (counters, timers, states). Communication, testing and interpretation are the real work (Req. XI).
4. The verdict must be computed on ESP32 B in software. No verdict anywhere else (Req. III).

## Architecture
| Device | Role |
|---|---|
| ESP32 A (`station_a`) | Production station: makes virtual parts at a configurable cycle time. Also a benchmark target over USB serial. |
| ESP32 B (`station_b`) | Inspection station: receives jobs, returns PASS/FAIL using the rule `(part_id + K) mod N == 0` -> reject, with N, K sent at run time. Configurable inspection time. Benchmark target for TCP/UDP/MQTT/Modbus. |
| Gateway (this Windows PC) | Python asyncio: queue, protocol translation, connectivity tracking, benchmark harness, HTTP/WebSocket/MQTT operator interface. |
| Operator PC | Browser/MQTT client. Can be the same PC in practice. |

Network: the gateway PC provides the Wi-Fi (Windows mobile hotspot) so the team owns the network. USB serial (A <-> gateway) is wired and is **reported separately** from the Wi-Fi protocols.

## Technology decisions (fixed, do not revisit)
- **Firmware:** two ESP32 boards, PlatformIO + Arduino framework, one project each: `firmware/station_a`, `firmware/station_b`.
- **ESP32 libraries:** `256dpi/arduino-mqtt` (MQTT), `emelianov/modbus-esp8266` (Modbus TCP server).
- **Gateway:** Python 3.14 on Windows with `asyncio`, `pyserial`, `aiohttp` (HTTP + WebSocket), `paho-mqtt`, `pymodbus`. If a package has no 3.14 wheel, report it and do not silently switch Python versions.
- **Broker:** Mosquitto with `password_file` and an ACL file, `allow_anonymous false`.
  - Mosquitto 2.1.4 is already installed at `C:\Program Files\mosquitto` (not on PATH). Call it by full path, e.g. `& "C:\Program Files\mosquitto\mosquitto.exe"`, `mosquitto_passwd.exe`, `mosquitto_pub.exe`, `mosquitto_sub.exe`. Do not reinstall it.
- **Integrity:** CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflection, xorout 0x0000. Check value for ASCII `123456789` is `0x29B1`. Implement identically in C++ and Python and unit-test against that value.
- **ESP32 Wi-Fi power save OFF** (`WiFi.setSleep(false)`), otherwise latency numbers are distorted.
- **TCP_NODELAY on** for every TCP socket (ESP32 and gateway).
- **One outstanding benchmark request at a time** (stop-and-wait). Next request is sent after the previous response or its deadline. The rate limiter paces sends; RTT is measured on the gateway with a monotonic clock (`time.perf_counter`).

## Shared protocol code and tests
- Message formats: `docs/messages.md` (ATR, SLIP, length framing, JSON messages, MQTT topics, Modbus registers).
- C++: `firmware/lib/s7proto/` (both `platformio.ini` have `lib_extra_dirs = ../lib`). Python: `gateway/s7proto/`. Keep them byte-identical.
- Tests (from the repo root): `python -I -m unittest discover -s gateway/tests -t gateway -v`. `test_cpp_parity.py` compiles the C++ with `g++` (installed) and compares its output with Python's. If you change either side, run the tests.

## Hardware (verified with esptool 4.11.0, 2026-12-24)
| Board | Port | USB bridge | Chip | MAC |
|---|---|---|---|---|
| station_a | COM6 | CP210x (VID 10C4:PID EA60) | ESP32-D0WD-V3, rev v3.1, dual core 240 MHz, 40 MHz crystal | 30:76:f5:e6:97:20 |
| station_b | COM5 | FTDI (VID 0403:PID 6001) | ESP32-D0WD-V3, rev v3.1, dual core 240 MHz, 40 MHz crystal | 38:18:2b:8b:b3:28 |

Ports are set in each `platformio.ini` (`upload_port`, `monitor_port`). Windows can reassign COM numbers when re-plugged; re-check with `pio device list`. Both boards run a hello-world that prints `Hello from station_x` at 115200 baud (verified).

## Requirements (from the PDF)
**System (I-XI)**
- I. Production mode and Benchmarking mode, selectable from the operator PC.
- II. Batch starts with an operator-given target count. Each part gets a unique `part_id`; it is produced, queued, inspected and recorded accepted/rejected.
- III. Rule form fixed `(part_id + K) mod N == 0` -> reject. N, K are given by the examiner at the demo and sent to ESP32 B at run time as a validated command (with id + ack), applied live. Not hard-coded, no pre-stored pattern. Evidence in captures/logs: a job request and a matching result with the same id.
- IV. Gateway inspection queue with a defined capacity. The full-queue policy (block production OR raise Fault) must be documented.
- V. Production cycle time and inspection time are run-time configurable (examiner-assigned). Must work when production outpaces inspection (queue fills, policy exercised) and the reverse (queue near empty).
- VI. States: Idle, Running, Paused, Fault. Batch complete = all target parts produced AND inspected, with final accepted/rejected counts reported.
- VII. Every command/job has a unique id (`job_id`/`cmd_id`) preserved unchanged across protocol boundaries. Acks, timeouts, bounded retries. Report three **separate** events and never merge them: (1) **Delivery** (bytes arrived / broker accepted publish / Modbus write returned success), (2) **Acceptance** (receiver parsed, validated, agreed to act), (3) **Completion** (work finished, with explicit result, e.g. PASS/FAIL for part_id).
- VIII. Duplicate prevention: same id received twice is executed at most once.
- IX. Detect disconnection and stale data (missing heartbeats, result older than a defined age); enter a safe state, never accept stale readings as new.
- X. **(M2)** Basic authenticated access and command validation over MQTT: unauthorised or malformed commands are rejected **and logged**.
- XI. Keep the simulation simple.

**Application Test Record (ATR)**, identical for every protocol; big-endian:
| Field | Bytes | Notes |
|---|---|---|
| test_id | 2 | identifies the benchmark run |
| seq | 4 | starts at 0 within the run |
| payload_len | 2 | 16, 64 or 128 (excludes the 8-byte header) |
| payload | payload_len | `payload[i] = (seq + i) mod 256` |
| crc16 | 2 | CRC-16/CCITT over header + payload |

Receiver regenerates the payload from seq, compares it and checks the CRC. CRC is for accidental corruption only, not security.

**Test matrix** (every protocol): payload 16/64/128 B; 500 messages per run; requested rate 10 and 50 msg/s; 3 repetitions per condition; normal and controlled-fault runs reported separately. Always record the **achieved** rate.
Protocols: USB serial (SLIP), TCP (length-prefix), UDP, MQTT QoS 0, MQTT QoS 1, Modbus TCP. That is 6 protocols x 3 sizes x 2 rates x 3 reps = **108 normal runs** (plus fault runs).

**Required measurements (with units)**
- RTT mean, median, p95 in ms, measured on one device with a monotonic timer (never subtract two devices' clocks).
- RTT variability: standard deviation and jitter, ms.
- Goodput: correct, unique payload bytes/s (exclude headers, framing, retries, duplicates).
- Delivery success rate: % of requests with a valid response within a stated deadline.
- Error counts: missing, corrupted, duplicate, out-of-order/late.
- Recovery time: s, from controlled interruption to first correct response after reconnect.

## Milestone 2 deliverables
1. **Production link choice** for B <-> gateway: Modbus TCP, MQTT QoS 1, or the retained custom TCP. Chosen after benchmarking, justified with own data. Whatever is chosen needs job ids, acks, a completion event distinct from transport success, and stale + duplicate protection. If Modbus: a team-designed register block with a sequence/completion handshake, and a Modbus write success is NOT completion.
2. **Operator interface** adds MQTT status/command (keep HTTP + WebSocket) with auth and validation; unauthorised/malformed commands rejected and logged.
3. **Full benchmark** of all six protocols over the matrix with payload+CRC validation and error tallies. MQTT: time the response from the receiving *application*, not the broker ack; compare QoS 0 vs 1. Modbus: account for write/read transactions and prevent stale results.
4. **Controlled fault tests:** omit, duplicate, corrupt-after-CRC, disconnect/reconnect (recovery time), reject an unauthorised MQTT command.
5. **Protocol-choice justification** per task (streaming production counts, commanding an inspection, operator status), using own measurements.

**Submission contents (each milestone):** source + config for all devices and bench scripts; reproducible setup/test instructions; architecture + state diagrams; message specs (M2 also **MQTT topic list and Modbus register map**); raw CSV results; annotated Wireshark captures + serial logs; comparison plots with units + written interpretation; protocol-choice justification; contribution table (tasks, no percentages); live demo with individual oral explanation.

## Rebuilt from M1 (only what M2 needs)
- SLIP framing + ATR over USB serial (A <-> gateway), for the benchmark.
- Length-prefixed TCP messages (B <-> gateway), the retained custom TCP candidate and benchmark.
- Minimum production core: states Idle/Running/Paused/Fault, bounded queue, job ids, duplicate suppression, delivery/acceptance/completion.
- HTTP commands (Start/Pause/Resume/Stop) + WebSocket status, since M2 keeps them.
Skip anything else from M1.

## Folder layout
- `firmware/station_a/`, `firmware/station_b/`: PlatformIO projects. WiFi/MQTT credentials in a git-ignored `include/secrets.h` (commit `secrets.example.h`).
- `gateway/`: Python gateway (asyncio).
- `bench/`: test scripts, fault tests, analysis scripts. The benchmark harness itself (six transports, runner, fault injection, resumable campaigns) is `gateway/s7gw/bench/`, because the gateway runs it; see `docs/benchmark.md`.
- `results/`: raw CSVs and captures from real runs only.
- `docs/`: project PDF, diagrams, message specs, MQTT topics, Modbus register map, justification.
- `docs/report/`: the Milestone 2 Word report, built by `docs/report/build_report.py` from `docs/report/figures/` (made by `bench/analyze.py` and `bench/diagrams.py` from `results/`). Production link chosen: retained custom TCP.
- Mosquitto config in `mosquitto/` (`mosquitto.conf`, `acl` committed; password file git-ignored).

## Working style
- Beginner: small steps, plain language, give the exact command and expected output.
- Before running anything that changes hardware, flashes boards or opens the network to others, say what it does.
- Commit only when asked. Never commit secrets.
