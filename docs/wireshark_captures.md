# Wireshark captures: what to take and what to annotate

Written for: the one developer of this project (beginner). Wireshark captures are part of the submission ("annotated Wireshark captures + serial logs"). Save every capture in `results/captures/` (create the folder). Only real captures from real runs; never edit a capture.

## Before you start (once)
1. Install Wireshark (include **Npcap**). Run it as a normal user; if no interface shows packets, reopen it as Administrator.
2. Pick the capture interface: the one that has the IP **192.168.137.1** (the Windows hotspot, often named "Local Area Connection\* N"). All Wi-Fi traffic between the gateway and B passes here.
   - MQTT: gateway to broker is on the same PC (loopback). To see it use the interface **Npcap Loopback Adapter**. Broker to B is on the hotspot interface.
3. Find B's IP: `ping station-b.local` (or look at B's USB debug text). Write it down as `B_IP`.
4. Turn on **View > Time Display Format > Seconds Since Beginning of Capture**.
5. **The Mosquitto broker must be running for every capture, even TCP, UDP and Modbus ones** (known limitation: with the broker stopped, B's TCP/UDP/Modbus answers stall for about 3 s, see `docs/benchmark.md` section 8). Start it from the repo root: `& "C:\Program Files\mosquitto\mosquitto.exe" -c mosquitto/mosquitto.conf -v`.
6. Gateway server must be stopped. Run the commands from the `gateway` folder (`cd gateway`), as in `docs/benchmark.md` section 2.

## Rules for every capture
- Short: use a small run (`--count 20` to `--count 50`), not 500 messages. Use a new campaign name (for example `cap_tcp`). These runs are only for evidence; do not mix them into the `main` campaign.
- Start Wireshark capture first, then the command, then stop capture when it ends.
- Use a capture filter (box before you press start) so the file stays small.
- Save as `results/captures/<date>_<what>.pcapng`. Write in a small text file next to it (`<same name>.md`): date, firmware commit (from the heartbeat), command used, what you expect to see.
- Do not capture your password. The MQTT CONNECT packet shows the username and password in clear text. Only capture MQTT with a **test** user, or blur it: do not publish that capture. Tell your teammate if you are unsure.

## The captures to take

| # | Name | Why (requirement) | Capture filter | Command |
|---|---|---|---|---|
| 1 | `tcp_bench` | TCP, length prefix, ATR, NODELAY | `host B_IP and tcp port 5001` | `python -m s7gw.bench --campaign cap_tcp --protocols tcp --sizes 64 --rates 10 --reps 1 --count 20` |
| 2 | `udp_bench` | UDP, one record per datagram | `host B_IP and udp port 5002` | same with `--protocols udp` |
| 3 | `modbus_bench` | Modbus write (FC16) then reads (FC4), REQ_SEQ/ACK_SEQ/DONE_SEQ handshake | `host B_IP and tcp port 502` | same with `--protocols modbus` |
| 4 | `mqtt_qos0` | QoS 0: no PUBACK | `tcp port 1883` (use loopback adapter, then repeat on the hotspot interface) | `--protocols mqtt_qos0` |
| 5 | `mqtt_qos1` | QoS 1: PUBLISH then PUBACK | same | `--protocols mqtt_qos1` |
| 6 | `fault_duplicate_tcp` | duplicate request, device answers twice | as #1 | `python -m s7gw.bench --campaign cap_dup --protocols tcp --sizes 64 --rates 10 --reps 1 --count 20 --faults duplicate --fault-first 5 --fault-every 7` |
| 7 | `fault_corrupt_tcp` | bit flipped after CRC, NAK `BAD_CRC` | as #1 | same as #6 with `--campaign cap_corrupt --faults corrupt` |
| 8 | `fault_disconnect_tcp` | FIN/new SYN, recovery time | as #1 | same as #6 with `--campaign cap_disc --faults disconnect` |
| 9 | `mqtt_unauthorised` | Req. X: unauthorised command rejected | `tcp port 1883` | run `python bench\mqtt_operator_test.py` (it sends a bad-token command) |
| 10 | `production_job` | Req. III/VII: job request and result with the same id | `host B_IP` | run a short production batch (10 parts) from the web page |

Serial (USB) has no Wireshark packets. Its evidence is the **serial log** (`bench/serial_log.py`, or the gateway's `.jsonl` log). Keep it with the captures. Mention clearly that serial is reported separately.

## What to annotate (for each capture)
Use Wireshark: right-click a packet > **Packet Comment**, or **Edit > Mark Packet** and colour it. Then **File > Save**. Also put a screenshot of the annotated view in the report. Say in plain words:

- **TCP (#1):** the first 3 packets (SYN, SYN-ACK, ACK = connection). One request: the 2-byte length prefix, then the ATR (test_id, seq, payload_len, payload, CRC). The echo coming back. Mark the ACK-only packets. Mark one pair "request at t=..., answer at t=...: this is one RTT".
- **UDP (#2):** one datagram = one record, no handshake, no ACK. If one is missing it just never comes back.
- **Modbus (#3):** use filter `mbtcp`. Mark the FC16 write (delivery only), then the FC4 reads. Mark the read where `ACK_SEQ` and `DONE_SEQ` equal `REQ_SEQ`: that is **completion**. Point out the "write success is not completion" step. Count packets per request (matches `transactions_per_msg`).
- **MQTT (#4, #5):** filter `mqtt`. Mark CONNECT, SUBSCRIBE, PUBLISH (request topic `s7/bench/b/req/q0` or `q1`), the PUBLISH of the answer (`.../resp/...`). QoS 1 only: mark PUBACK = broker accepted (delivery), different from the answer = completion.
- **Duplicate (#6):** mark the two identical requests and the two answers; the second answer is the one counted `duplicate`.
- **Corrupt (#7):** mark the request whose payload is different from the expected `(seq+i) mod 256`; mark the 9-byte NAK reply.
- **Disconnect (#8):** mark FIN/RST, then the new SYN, then the first correct answer. The time between = recovery time (compare with `recovery_s` in the CSV).
- **Unauthorised MQTT (#9):** mark the PUBLISH on `s7/op/cmd` with the wrong token and the `ack` with `"status":"rejected","reason":"unauthorized"`. Also show the matching line in the reject log.
- **Production (#10):** mark the job request with its `job_id` and the result with the **same** `job_id` and `PASS`/`FAIL`. This is the evidence required by Req. III.

For every annotation write: what it is, which requirement/column it supports, and the packet time. Compare at least one RTT read from Wireshark with the CSV RTT. They should be close but not equal (Wireshark times on the wire, the CSV times in Python).

## What not to do
- Do not use Wireshark times to fill any results CSV. The CSVs come from `time.perf_counter()` in the gateway only.
- Do not describe anything you did not capture.

## Captures taken on 2026-12-24 (all 10 done, from the command line)
Taken with `dumpcap` by the scripts in `bench/captures/` (the helper is `bench/capture_tools.py`), same interfaces and filters as the table above. **How to repeat:** start the broker, then run e.g. `python bench/captures/cap6_8_tcp_faults.py` (take) and `... annotate` (add the comments). Captures 4 and 5 need `CAPTEST_PW_FILE` (a file holding the test user's password); 9 needs the gateway server running first and `CAPOP_PW_FILE`, `CAPTEST_PW_FILE`.
- **Raw captures** (untouched) are in `results/captures/raw/`. The annotated files next to them were made with `editcap -a` (packet comments only); `capture_tools.check_same_packets` showed the same packets and bytes.
- **No real password or token in any file.** MQTT sends the password in clear text, so the benchmark logs in as the throwaway user `captest` for captures (`S7_MQTT_USER` / `S7_MQTT_PASS` environment variables, read by `gateway/s7gw/bench/__main__.py`), and capture 9 uses `captop` and a fake token. Both users were in `mosquitto/acl` (rights limited) and in the git-ignored password file while the captures were taken. `python bench/capture_tools.py scan <files>` searches for every real secret and prints only clean / found. **Both users were removed (2026-12-24, commit `3cf0eac`)** from `mosquitto/acl` and the password file, so the passwords visible in the MQTT captures no longer work. To take captures 4, 5 or 9 again, add a throwaway user back first: put its `user` block back in `mosquitto/acl` (see commit `59c8569`), add it with `mosquitto_passwd` to the git-ignored password file, restart the broker, and remove it again afterwards.
- **The broker must run** for every capture (known limitation, `docs/benchmark.md` section 8). The first `tcp_bench` attempt (broker stopped) is kept as `..._BAD_broker_stopped`.
- The CSVs of the evidence runs are in `results/bench/cap_*` (not part of the `main` or `faults` campaigns). They record gateway commit `75ce732-dirty` because the capture tools were not committed yet.

| # | Files in `results/captures/` | What it shows | Packet to point at |
|---|---|---|---|
| 1 | `20261224_tcp_bench` | TCP: connection, 2-byte length prefix + ATR, echo | 1-3 handshake; 4 request, 5 echo (one RTT) |
| 2 | `20261224_udp_bench` | UDP: one datagram = one ATR, no handshake, no ACK | 1 request, 2 answer |
| 3 | `20261224_modbus_bench` | Modbus: FC16 write is delivery only, completion is a FC4 read | 7 write (REQ_SEQ), 8 write response, **10 read: ACK_SEQ = DONE_SEQ = REQ_SEQ** |
| 4 | `20261224_mqtt_qos0_loopback`, `_hotspot` | QoS 0: no PUBACK anywhere | request/answer PUBLISH 12 and 14 (loopback) |
| 5 | `20261224_mqtt_qos1_loopback`, `_hotspot` | QoS 1: PUBACK = delivery to the broker, the answer = completion | loopback 12 request, 14 PUBACK, 16 answer |
| 6 | `20261224_fault_duplicate_tcp` | same request sent twice, B answers twice, the second is counted `duplicate` | 19+20 requests, 22+23 answers |
| 7 | `20261224_fault_corrupt_tcp` | bit flipped after the CRC, B sends a 9-byte NAK `BAD_CRC` | 21 bad request, 22 NAK |
| 8 | `20261224_fault_disconnect_tcp` | FIN, new SYN, first correct answer = recovery time | 21 FIN, 22 SYN, 29 first answer |
| 9 | `20261224_mqtt_unauthorised` | wrong token and malformed command rejected (and logged); broker refuses a user without rights | 20 command, 28 `unauthorized`, 48 `bad_json`, **69 PUBACK "Not authorized (135)"** |
| 10 | `20261224_production_job` | rule sent at run time; job and result with the same `job_id` | 5 `set_rule` N=4 K=0, **13 job 6383, 16 result 6383**, 31/35 first FAIL |
Each capture has a `.md` note next to it (command, firmware, what it shows, wire RTT versus CSV RTT).
