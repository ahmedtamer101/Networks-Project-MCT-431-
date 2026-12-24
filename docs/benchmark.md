# Benchmark: six protocols, same record, one clock

What it does: the gateway sends test records (ATR, `docs/messages.md` section 2) to a device and times how long the correct answer takes to come back. Every protocol carries the same record, checked the same way, timed with the same clock, so the protocols can be compared fairly.

| Protocol (`protocol` name) | Device | Path | Framing |
|---|---|---|---|
| USB serial (`serial`) | A | COM port, 115200 baud, wired | SLIP |
| TCP (`tcp`) | B | Wi-Fi, B port 5001, TCP_NODELAY | 2-byte length prefix |
| UDP (`udp`) | B | Wi-Fi, B port 5002 | one datagram per record |
| MQTT QoS 0 (`mqtt_qos0`) | B | gateway -> Mosquitto (this PC) -> B -> Mosquitto -> gateway | MQTT, topic `s7/bench/b/req/q0` -> `.../resp/q0` |
| MQTT QoS 1 (`mqtt_qos1`) | B | same, QoS 1 both ways | MQTT, `.../q1` |
| Modbus TCP (`modbus`) | B | Wi-Fi, B port 502, unit 1 | register block, `docs/messages.md` section 10 |

USB serial is wired and goes to a different board, so it is **reported separately** from the five Wi-Fi protocols.

The devices only answer: a good record comes back unchanged (echo), a damaged one gets a 9-byte NAK. They never decide anything else. On B the answers come from a separate task (`firmware/station_b/src/bench.cpp`), so benchmark traffic cannot delay production.

## 1. One-time setup
1. **MQTT login for B** (once; the passwords are never printed or committed):
   ```
   python mosquitto/make_users.py --add station_b
   ```
   Expected: `added user station_b ...` and `appended MQTT_HOST/MQTT_USER/MQTT_PASS to firmware\station_b\include\secrets.h.`
2. **Restart the broker** if it was running (it reads users and `set_tcp_nodelay` only at start).
3. **Flash both boards** (each reports its firmware commit in its heartbeat; flash from a committed state so the CSVs show a clean commit, not `-dirty`):
   ```
   cd firmware/station_a ; pio run -t upload
   cd ../station_b ; pio run -t upload
   ```
4. Python package: `python -m pip install pymodbus` (3.17.0 used; it has a Python 3.14 wheel).

Check B: its USB debug text (115200 baud) shows `BENCH responders up: TCP 5001, UDP 5002, Modbus 502, ...` and `BENCH mqtt: connected ... as station_b`.

## 2. Running it
The broker must run (MQTT), the hotspot must be on (B), A must be on USB.

**From the web page** (gateway server running, `docs/operator_interface.md`): choose **Benchmarking** mode. Then either
- *one run*: protocol, payload, rate, number of messages, fault -> **Run one** (saved in `results/bench/single_<time>/`), or
- *whole matrix*: plan + campaign name -> **Start / resume**. **Stop benchmark** stops after the current message.

The same actions exist over MQTT (`bench_run`, `bench_matrix`, `bench_stop` on `s7/op/cmd`, with the token).

**From the command line** (gateway server **stopped**, both want COM6). From the `gateway` folder:
```
python -m s7gw.bench --campaign smoke_1 --preset smoke          # 6 protocols x 20 messages (about 20 s)
python -m s7gw.bench --campaign main    --preset normal         # the full matrix: 108 runs x 500 messages
python -m s7gw.bench --campaign faults  --preset fault          # 6 protocols x 4 faults x 500 messages
python -m s7gw.bench --campaign try --protocols tcp udp --sizes 64 --rates 50 --reps 1 --count 100
```
Options: `--serial COM6`, `--b-host station-b.local` (or B's IP), `--deadline-ms 1000`, `--modbus-poll-ms 10`.

**Resume.** A run is saved only when it has finished. If the matrix is stopped (Stop, Ctrl+C, a crash, a dead link), start the **same campaign name with the same plan** again: finished runs are skipped, the unfinished one is done again from the start. A campaign name that already exists with a different plan is refused. After 2 failed runs in a row (e.g. B unreachable) the campaign pauses by itself; fix the link and resume.

**Presets**
| Preset | Runs | Contents |
|---|---|---|
| `normal` | 108 | 6 protocols x payload 16/64/128 B x 10 and 50 msg/s x 3 repetitions, 500 messages each |
| `fault` | 24 | 6 protocols x 4 faults, 64 B, 10 msg/s, 500 messages, a fault at seq 25, 75, 125, ... (10 per run). With `--reps 3 --first-rep 2` and a new campaign name: repetitions 2 and 3 only (48 runs) |
| `smoke` | 6 | 6 protocols, 64 B, 10 msg/s, 20 messages |
| `smoke_fault` | 24 | 6 protocols x 4 faults, 20 messages, a fault at seq 5, 12, 19 |

Order: repetition 1 of every condition, then repetition 2, then 3, so slow changes in the Wi-Fi spread over all conditions.
Time needed for `normal`, rough (it depends on the achieved rates): 500 messages at 10 msg/s take 50 s, at 50 msg/s at least 10 s; 54 runs of each, so about an hour or more.

## 3. Method
- **Stop-and-wait.** One request is outstanding at a time. The next one is sent at `max(previous scheduled time + 1/rate, end of the previous request)`. So nothing is sent in bursts to "catch up", and over a whole run the achieved rate does not go above the requested one (no run of `main` or the fault campaigns did). One gap can be a little shorter than `1/rate` right after a late send, because the next send keeps its own schedule. When answers are slower than `1/rate` (for example 20 ms at 50 msg/s) the **achieved** rate is lower than the requested one; it is always computed and recorded.
- **Deadline:** 1000 ms per request (`deadline_ms`, recorded). An answer after the deadline does not count as success.
- **One clock.** Every time is `time.perf_counter()` on the gateway PC. RTT = time the answer arrived minus time just before the send. Device clocks are never used.
- **Accurate pacing on Windows** (`gateway/s7gw/bench/timing.py`): during a run the gateway asks Windows for a 1 ms timer (`timeBeginPeriod(1)`), sleeps until 1.5 ms before the send time and busy-waits the rest, raises the benchmark thread's priority, and shortens Python's thread switch interval to 0.5 ms. The pacing error of every message (`t_send - t_sched`) is saved, and its 95th percentile and maximum are in the summary.
- **No event loop inside the measurement.** Each run uses blocking calls in its own thread, so an answer is time-stamped when it arrives. Serial answers are time-stamped by the serial reader thread right after the bytes are read. MQTT: the gateway drives the paho network loop itself (no paho thread); the time is taken in the message callback.
- **MQTT timing ends at B's answer**, never at the broker's PUBACK. The PUBACK time (QoS 1) or "written to the socket" time (QoS 0) is kept separately as `t_delivery_ms`.
- **Modbus**: one request = FC16 write of the block with a new `REQ_SEQ` (delivery), then FC4 reads every 10 ms (`--modbus-poll-ms`) until `ACK_SEQ` and `DONE_SEQ` equal `REQ_SEQ` and `RES_CRC` is correct. The first read is sent right after the write. Older register contents are never accepted. Every write and read is counted (`transactions`, `transactions_per_msg`).
- **A fresh connection per run**, opened before the run's clock starts (connection setup is not inside the RTTs). Every run has a new `test_id`.
- **Production links stay open** during a benchmark: A and B keep sending their 1 s heartbeats (A's share the serial wire with the benchmark). That is the real system; it is recorded here, not hidden.
- **B checks its sockets every 1 ms when it is idle** (FreeRTOS `vTaskDelay(1)`), so up to about 1 ms of each Wi-Fi RTT can be B waiting for its next check. The same for every Wi-Fi protocol.

## 4. What is measured (per run, `summary.csv`)
Every request ends as exactly one of:
- **ok**: the correct echo of this seq arrived within the deadline.
- **corrupted**: a NAK for this seq came back (the device found it damaged), or the answer itself was damaged (failed the length/CRC/payload check). Modbus: also a block the device rejected.
- **missing**: nothing usable within the deadline.

Extra things that arrive are counted as events, never as answers: **duplicate** (a second copy of an answer already used), **late** (the answer to an earlier seq, after its deadline), **out_of_order** (an answer to a seq not sent yet), **foreign** (another run's `test_id`), **bad_frame** (a damaged frame while nothing was waiting). `n_out_of_order_or_late` = late + out_of_order + foreign.

| Column | Unit | Meaning |
|---|---|---|
| `rtt_mean_ms`, `rtt_median_ms`, `rtt_p95_ms`, `rtt_min_ms`, `rtt_max_ms` | ms | over **ok** requests only. p95: linear interpolation between the nearest ranks |
| `rtt_std_ms` | ms | sample standard deviation (n - 1) |
| `jitter_ms` | ms | mean of \|RTT(i) - RTT(i-1)\| over consecutive ok requests, in send order |
| `goodput_B_s` | bytes/s | (ok requests x payload_len) / duration. Payload only: no header, CRC, framing, duplicates or retries |
| `duration_s` | s | first send to the end of the last request (its answer or its deadline) |
| `achieved_rate_msg_s` | msg/s | (requests - 1) / (last send time - first send time) |
| `success_pct` | % | ok / requests, with the deadline in `deadline_ms` |
| `n_missing`, `n_corrupted`, `n_duplicate`, `n_out_of_order_or_late` | count | error counts (see above) |
| `delivery_mean_ms` | ms | send -> transport-level delivery (serial/TCP/UDP: write returned; MQTT: PUBACK / written; Modbus: FC16 response). Not completion |
| `transactions_per_msg` | count | Modbus only: writes + reads per request |
| `send_late_p95_ms`, `send_late_max_ms` | ms | pacing error: actual send time - scheduled send time |
| `n_disconnects`, `n_recoveries`, `recovery_mean_s`, `recovery_max_s`, `recovery_list_s` | count, s | recovery time = from the interruption to the first correct answer after reconnecting |
| `injected` | count | requests that carried a controlled fault |
| metadata | | `date_start`, `date_end`, `gw_commit` (gateway code), `fw_a`, `fw_b` (firmware commits from the heartbeats), `b_rssi_dbm_start/end`, `deadline_ms`, `test_id`, `conditions` (port, baud, broker, poll interval, Python, OS) |

## 5. Controlled faults
Injected by the gateway at `seq = fault_first`, then every `fault_every`. Fault runs are a separate campaign (`kind = fault`) and are reported separately from normal runs.

| Fault | What the gateway does | Expected result |
|---|---|---|
| `omit` | does not send the request at all | counted **missing** after the deadline (detection of a lost message) |
| `duplicate` | sends the same request twice | the device answers twice: the 2nd answer is counted **duplicate** and not used. **Modbus:** B sees the same `REQ_SEQ` again and does not execute it (Req. VIII), so there is no 2nd answer |
| `corrupt` | flips one payload bit **after** the CRC was computed | the device finds the CRC wrong and sends a NAK: counted **corrupted**, `nak_status = BAD_CRC` |
| `disconnect` | closes the connection and opens it again, just before the request | **recovery time** from the close to the first correct answer. Serial: the COM port is closed and reopened (includes the 0.25 s reopen wait and the 0.1 s stale-byte discard). TCP/Modbus: new TCP connection. MQTT: new broker session + subscribe. UDP: new socket (UDP has no connection, so this mostly measures socket setup) |

If a link breaks by itself during a run, the request is counted missing, the gateway reconnects, and that recovery is timed too (`disconnect` event marked "unplanned").
A physical interruption (cable, hotspot) is not automated here; the production fault tests in `docs/policies.md` cover those.

## 6. Files
```
results/bench/<campaign>/plan.json           the plan (checked on resume)
results/bench/<campaign>/summary.csv         one row per finished run: metadata + all statistics
results/bench/<campaign>/runs/<run_key>.csv  raw: one row per request, one row per extra event
results/logs/<time>_bench_<campaign>.jsonl   gateway log (command line), or <time>_gateway.jsonl (web page)
```
`run_key` = `normal_<protocol>_p<payload>_r<rate>_rep<n>` or `fault-<fault>_...`.
A raw CSV starts with `#` lines (metadata, including the date, firmware commits and the achieved rate), then the header. Read it with `pandas.read_csv(path, comment="#")`.
Raw columns: `seq`, `t_sched_s`, `t_send_s`, `t_delivery_ms`, `t_recv_s` (s from the start of the run), `rtt_ms`, `status`, `fault`, `nak_status`, `transactions`, `recovery_s`, `note`.

## 7. Serial junk fix (from the known issue in `docs/operator_interface.md`)
Right after opening the COM port the gateway empties its input buffer and also throws away anything that arrives in the next 0.1 s (old contents of the USB driver, not news from A), and logs how many bytes that was (`port_open`, `discarded_bytes`). Junk that still arrives (not JSON, not a benchmark record, or a broken SLIP frame) is logged as a **count**: at most one `junk` line per second, with the number of pieces, the reasons and one sample. Before, every piece was its own log line (6,200 lines in half a second once). The junk was intermittent, so a quiet log shows the fix working, not that the cause is gone.
A single junk piece right after opening is normal: if A is in the middle of a heartbeat when the port opens, the first part is thrown away and the rest arrives as one broken piece (seen once on 2026-12-24: `te":"Idle","fw":"75c16fa"}`).

**Open issue: the PC sometimes receives more bytes than the line can carry.** In the station B debug capture of 2026-12-24 (`results/logs/20261224_021404_station_b_serial_smoke.txt`, FTDI bridge on COM5, `bench/serial_log.py`), B printed `Gateway connected from 192.168.137.1` once, but the file holds 2,257 copies of it within 1.95 s, about 124 KB. At 115200 baud at most about 11.5 KB/s can arrive. So the copies were made on the PC side (USB driver or pyserial), not by B. It started 6 s after the port was opened, so it is not only an "after opening" effect, and it is not specific to the CP210x bridge on COM6. Cause unknown. Effect on the benchmark if it hit COM6 during a serial run: the copies would be counted as **duplicate** answers (never used as answers, but an artefact, not a property of the protocol). The serial runs recorded so far show 0 duplicates. Check `n_duplicate` of every serial run before using it.

## 8. Limits, stated honestly
- 115200 baud limits USB serial: a 138-byte record takes about 12 ms each way on the wire alone. Changing the baud rate would need both firmware and gateway changes and must then be recorded.
- Hotspot round trips vary by themselves (a 20-packet ping to B on 2026-12-24: 4 to 20 ms, average 8 ms; not part of any CSV). Repetitions and the interleaved order are there for this reason.
- The ESP32 MQTT library waits for the broker's PUBACK inside a QoS 1 publish, so B is blocked until the broker has acknowledged its answer. The broker forwards the answer to the gateway at the same time, so this does not lengthen the measured RTT; it only means B could not take the next request sooner (with stop-and-wait it never has to).
- Recovery times for the `disconnect` fault are reconnects started by the gateway itself, not real outages.
- **USB serial at 50 msg/s does not reach 50 msg/s even when its RTT is below 20 ms (64 B).** The raw rows show the reason: the serial `write()` call sometimes returns only about 57 ms after the send started, although the answer was already back after about 16 ms (`t_delivery_ms` against `rtt_ms`). The send loop waits for `write()`, so the next request is late. The RTT is still correct (the reader thread time-stamps the answer). Cause inside the Windows USB-serial driver: not known. Counts per size: `docs/report/figures/numbers.json`, `serial_write_delay`.
- In `omit` fault runs the achieved rate is about 8.5 msg/s instead of 10: the gateway waits the full deadline for each request it did not send.
- **Known limitation: with the broker stopped, station B's TCP, UDP and Modbus responders stall (measured 2026-12-24, firmware `75c16fa`).** B runs all four benchmark responders in one task (`benchTask` in `firmware/station_b/src/bench.cpp`). When the broker is not running, B tries to reconnect to MQTT every 3 s, and each `mqtt.connect()` blocks for about 3 s, because the gateway PC does not answer the SYN to port 1883 at all (no refusal; a Wireshark capture on the hotspot shows the SYN and its retransmission 3 s later with no reply). While it waits, the other responders wait too. Evidence:
  - Same 20-message TCP run (64 B, 10 msg/s): broker running `cap_tcp_brokerup` 20/20 ok, median 12.45 ms, 10.0 msg/s; broker stopped `cap_tcp_brokerdown` 3/20 ok, 15 late, 1.1 msg/s. The four earlier runs `cap_tcp` to `cap_tcp4` (3, 2, 3 and 3 of 20 ok) were made with the broker stopped too.
  - B's debug log of the test: `results/logs/20261224_053000_station_b_broker_down.txt` (`BENCH mqtt: disconnected`, then `cannot connect ... lastError -3`).
  - **The production link on port 5000 is not stalled** (it runs in `loop()`, a different task): with the broker stopped, 20 heartbeats in 20 s, largest gap 1.011 s (`bench/hb_probe.py`). Production jobs were not run during this test.
  - If Modbus TCP is chosen for production, note that the Modbus server shares the stalled task.
  - **Earlier results are not affected:** `main` has 500/500 ok in all 108 runs (largest RTT 222 ms) and `faults` has a largest RTT of 202 ms; a 3 s stall would show as misses and RTTs near the 1000 ms deadline. The broker was running for all of them.
  - **Rule: start the broker before every benchmark or capture and keep it running.** The firmware was not changed. A possible fix (not done): run the MQTT connect/loop in its own task.

## 9. Test record: smoke tests on the real boards (2026-12-24)
Firmware on both boards and gateway code: commit `75c16fa` (reported in the heartbeats, recorded in every CSV). Hotspot Wi-Fi, B about -21 to -29 dBm. Broker with `set_tcp_nodelay true`. Command line (`python -m s7gw.bench`), except the last row. These are **20-message smoke tests** to prove the chain works; they are too short to compare protocols (use the full matrix for that).

**Normal, 64 B payload, 10 msg/s requested, 20 messages** (`results/bench/smoke_20261224/`, log `results/logs/20261224_021407_bench_smoke_20261224.jsonl`)
| Protocol | ok | RTT median ms | RTT p95 ms | std ms | achieved msg/s | Modbus transactions/msg |
|---|---|---|---|---|---|---|
| USB serial (A) | 20/20 | 15.446 | 15.638 | 0.099 | 10 | - |
| TCP | 20/20 | 13.256 | 24.7 | 6.954 | 10 | - |
| UDP | 20/20 | 10.986 | 19.54 | 4.592 | 10 | - |
| MQTT QoS 0 | 20/20 | 16.323 | 34.104 | 8.361 | 10 | - |
| MQTT QoS 1 | 20/20 | 17.639 | 26.934 | 4.668 | 10 | - |
| Modbus TCP | 20/20 | 26.886 | 45.468 | 8.025 | 10 | 2 |
Missing, corrupted, duplicate, late: 0 in every run. Pacing error (send - scheduled): p95 at most 0.297 ms, maximum 1.42 ms.

**Controlled faults, 64 B, 10 msg/s, 20 messages, fault at seq 5, 12, 19** (`results/bench/smoke_fault_20261224/`, log `results/logs/20261224_021430_bench_smoke_fault_20261224.jsonl`). All 24 runs gave exactly the expected tally:
| Fault | Result, every protocol |
|---|---|
| omit | 3 missing, 17 ok |
| duplicate | serial, TCP, UDP, MQTT QoS 0/1: 3 duplicates detected and not used, 20 ok. Modbus: 0 duplicates, 20 ok (B ignored the repeated REQ_SEQ) |
| corrupt after CRC | 3 corrupted (B or A sent a NAK, `BAD_CRC`), 17 ok |
| disconnect | 3 recoveries, 20 ok. Recovery times (s): serial 0.3888, 0.3864, 0.4375; TCP 0.0319, 0.0323, 0.0325; UDP 0.0064, 0.0094, 0.0109; MQTT QoS 0 0.0345, 0.0251, 0.0374; MQTT QoS 1 0.0313, 0.0301, 0.0239; Modbus 0.0710, 0.0785, 0.0967 |

**From the web page path** (gateway server, driven over its HTTP API, log `results/logs/20261224_021559_gateway.jsonl`): production batch of 20 (N=7, K=3: FAIL = parts 4, 11, 18), then Benchmarking mode and one Modbus run (128 B, 10 msg/s, 20 messages, `results/bench/single_20261224_021611/`: 20/20 ok, median 27.831 ms), then back to production, batch of 10 (N=4, K=0: FAIL = parts 4, 8). `bench/verify_server_log.py` passes all checks on both batches: production still works around a benchmark.
Note: in that run the pacing error was larger (p95 2.972 ms, maximum 4.497 ms) than from the command line (p95 at most 0.297 ms), because the server process has more busy threads (web page, MQTT status). **Run the full matrix from the command line.**

Station B's debug output during these tests: `results/logs/20261224_021404_station_b_serial_smoke.txt` (its `BENCH counts` lines match the requests above; see the open issue in section 7 about the repeated lines at 02:14:10-02:14:12).
**The full matrix and the full fault campaign were run (2026-12-24, results committed in `540e1bf`).** Both were run from the command line with firmware `75c16fa` on both boards, gateway `1722fba`, hotspot Wi-Fi:
- `--preset normal`, campaign `main`: 108/108 runs finished, 500/500 answers ok in every run, `n_duplicate` = 0 in all 18 serial runs. Data: `results/bench/main/`.
- `--preset fault`, campaign `faults`: 24/24 runs finished, tallies as expected. Data: `results/bench/faults/`.
- `--preset fault --reps 3 --first-rep 2`, campaign `faults_rep23`: fault repetitions 2 and 3 (48 runs), in a new folder so the first fault results stay unchanged. Data: `results/bench/faults_rep23/`.

The raw CSVs are saved unchanged. Analysis, plots, the protocol choice and the interpretation are in the report (`docs/report/MCT431_M2_Report.docx`, built by `bench/analyze.py` and `docs/report/build_report.py`). The Wireshark captures are listed in `docs/wireshark_captures.md`.

**Bad evidence runs (broker stopped, see the limitation in section 8; real data, not for comparison):** `results/bench/cap_tcp`, `cap_tcp2`, `cap_tcp3`, `cap_tcp4` (3, 2, 3, 3 of 20 ok) and `cap_tcp_brokerdown` (3 of 20). `cap_tcp_brokerup` (20/20) is the same test with the broker running. Their folders and logs in `results/logs/` are kept unchanged.
