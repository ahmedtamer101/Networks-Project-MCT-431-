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
