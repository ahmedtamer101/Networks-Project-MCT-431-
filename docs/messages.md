# Message specifications

Status: design for Milestone 2. Numbers marked *(default)* are starting values; they are configurable in the gateway and must be recorded with each run.
Code: `gateway/s7proto/` (Python) and `firmware/lib/s7proto/` (C++) implement sections 1-4 identically; `gateway/tests/` proves it.

Contents: 1 CRC, 2 ATR (benchmark record), 3 SLIP (serial), 4 length framing (TCP), 5 JSON application messages, 6 delivery / acceptance / completion, 7 heartbeats and staleness, 8 ids, duplicates, retries, 9 MQTT topics, 10 Modbus register map, 11 ports and endpoints.

All multi-byte numbers on the wire are **big-endian** (most significant byte first).

---

## 1. CRC-16/CCITT-FALSE

Polynomial 0x1021, initial value 0xFFFF, no bit reflection, final XOR 0x0000.
Check value: CRC of the 9 ASCII bytes `123456789` is **0x29B1**.
It detects accidental corruption only. It is not security.

## 2. ATR - Application Test Record (benchmark)

Same record for every protocol.

| Field | Bytes | Meaning |
|---|---|---|
| test_id | 2 | which benchmark run |
| seq | 4 | message number, starts at 0 in each run |
| payload_len | 2 | 16, 64 or 128 (does not count the 8-byte header or the CRC) |
| payload | payload_len | `payload[i] = (seq + i) mod 256` |
| crc16 | 2 | CRC-16 over header + payload (everything before the CRC) |

Total size = 8 + payload_len + 2, so 26, 74 or 138 bytes.

Example (test_id 1, seq 0, payload_len 16): `0001 00000000 0010 000102...0f <crc>`.

**Receiver (the device under test) does this, in this order:**
1. Length: at least 10 bytes, payload_len is 16/64/128, and total size matches. Else status `BAD_LENGTH` / `TOO_SHORT`.
2. CRC matches. Else `BAD_CRC`.
3. Regenerates the payload from seq and compares. Else `BAD_PAYLOAD`.

**Response to a good record:** the receiver sends the **same ATR back unchanged** (echo). The gateway checks the echo again and measures RTT on its own monotonic clock.

**Response to a bad record (optional NAK, 9 bytes):**

| Field | Bytes |
|---|---|
| test_id | 2 |
| seq | 4 |
| status | 1 (1 TOO_SHORT, 2 BAD_LENGTH, 3 BAD_CRC, 4 BAD_PAYLOAD) |
| crc16 | 2 (over the first 7 bytes) |

A NAK lets the gateway count a request as *corrupted* instead of *missing*. If a corrupted record is simply dropped, the gateway counts it as missing after the deadline. The NAK's test_id and seq come from a record that failed its CRC, so they are only a best guess.

**test_id range:** 0x0000-0x7AFF. On the USB serial link, JSON messages (section 5) and ATR frames share the same wire. A JSON message always starts with `{` (0x7B), so an ATR frame must never start with 0x7B. Station A answers every SLIP frame that does not start with `{` as an ATR (echo or NAK) and never treats it as a command; the gateway's serial reader sends such frames to the benchmark (or counts them as junk when no benchmark runs).
The gateway gives every benchmark run a new test_id (1..0x7AFF, saved in `gateway/state/bench_test_ids.json`), so an answer left over from an earlier run is recognised as *foreign* and never counted.
Both devices use the same responder, `atr_respond` (C++ and Python, tested byte-identical): a good record is echoed, anything else gets the NAK. Harness, statistics and file formats: `docs/benchmark.md`.

## 3. SLIP framing (USB serial, A <-> gateway)

Serial is a stream of bytes with no message boundaries, so we mark them. SLIP (RFC 1055) uses:

| Name | Value |
|---|---|
| END | 0xC0 |
| ESC | 0xDB |
| ESC_END | 0xDC |
| ESC_ESC | 0xDD |

A frame on the wire is `END` + data + `END`, where inside data:
- a data byte 0xC0 is sent as `0xDB 0xDC`
- a data byte 0xDB is sent as `0xDB 0xDD`

Example: data `01 C0 DB 02` -> wire `C0 01 DB DC DB DD 02 C0`.

Decoder rules (same in Python and C++): empty frames (`END END`) are ignored; `ESC` followed by anything other than ESC_END/ESC_ESC makes the whole frame bad; a frame longer than the buffer is bad; bad frames are dropped and counted, and decoding resumes at the next `END`.
Station A must not print debug text on the USB serial port while the link is in use (it would look like corrupted frames). Use a different channel for debug, or print only before the link starts.

## 4. Length framing (TCP, B <-> gateway)

TCP is a stream too. Each message is `[len_hi][len_lo][len bytes]`. `len` counts only the bytes after the 2-byte prefix and must be 1..65535 (our decoders also enforce a maximum of 512 *(default)*).
Example: `AA BB CC` -> `00 03 AA BB CC`.
A length of 0 or above the maximum means the stream is out of sync: **close the connection and reconnect**. (A reconnect is a recovery event and is timed.)
UDP needs no framing: one datagram = one message. MQTT and Modbus have their own framing.

## 5. JSON application messages

These are the production messages. They are sent as JSON text (UTF-8, no pretty-printing, at most 256 bytes) inside a SLIP frame (serial), a length frame (TCP) or an MQTT payload. Over Modbus the same information is carried in registers (section 10).

Every message has `"v":1` (version) and `"type"`. Every command has a `cmd_id`, every job has a `job_id`. Ids are unsigned 32-bit integers, chosen by the sender, and are **never changed** when a message crosses from one protocol to another.
Unknown fields are ignored. Missing or wrongly typed required fields reject the message.

### 5.1 Commands (gateway -> device)

| type | fields | to |
|---|---|---|
| `set_rule` | `cmd_id`, `N` (1..65535), `K` (0..65535) | B |
| `set_inspect_ms` | `cmd_id`, `ms` (0..60000) | B |
| `job` | `job_id`, `part_id` (1..4294967295) | B |
| `start` | `cmd_id`, `target` (1..65535), `job_base` (u32) | A |
| `pause`, `resume`, `stop` | `cmd_id` | A |
| `set_cycle_ms` | `cmd_id`, `ms` (10..60000) | A |

Examples:
```
{"v":1,"type":"set_rule","cmd_id":12,"N":7,"K":3}
{"v":1,"type":"job","job_id":41,"part_id":41}
```
The rule is: **reject when `(part_id + K) mod N == 0`**. N and K are sent at run time; nothing is stored in firmware. Station B (only B) decides the verdict.
Station A makes `part_id` 1..target and `job_id = job_base + part_id`, so job_ids stay unique across batches.

### 5.2 Station A -> gateway

```
{"v":1,"type":"part","job_id":41,"part_id":41}
```
The gateway answers with an `ack` (5.3). `rejected` with reason `queue_full` is the **full-queue policy: block production** - A holds the part and retries the same `job_id` until accepted. (Policy details go in the gateway document.)

### 5.3 Acceptance: `ack`

```
{"v":1,"type":"ack","cmd_id":12,"status":"accepted"}
{"v":1,"type":"ack","job_id":41,"status":"rejected","reason":"no_rule"}
{"v":1,"type":"ack","job_id":41,"status":"accepted","dup":true}
```
`status` is `accepted` or `rejected`. `reason` (when rejected): `bad_json`, `bad_type`, `bad_field`, `out_of_range`, `no_rule` (job before any rule), `busy`, `bad_state`, `queue_full`, `unauthorized`.
Operator interface only (section 9): `device_not_ready` (A or B not connected in time), `device_error` (a device did not answer), `device_rejected` (a device refused the command).
`"dup":true` means "I have seen this id before; I did not do it again" (section 8).

### 5.4 Completion: `result` (jobs) and `done` (commands)

```
{"v":1,"type":"result","job_id":41,"part_id":41,"verdict":"FAIL","N":7,"K":3}
{"v":1,"type":"done","cmd_id":12,"result":"applied"}
```
`verdict` is `PASS` or `FAIL` (FAIL = rejected part), computed on ESP32 B. N and K echo the rule that was used, as evidence that the live rule was applied.
For a command, `done` means the change is in effect (rule applied, state changed).

### 5.5 Heartbeat: `hb` (section 7)

```
{"v":1,"type":"hb","dev":"station_b","seq":87,"up_ms":88123,"state":"Running","rule_set":true,"busy":false,"fw":"a1b2c3d","rssi":-41}
```
`fw` is the git commit the firmware was built from (`-dirty` = built with uncommitted changes), so every benchmark run records the firmware that really ran. `rssi` (B only) is the Wi-Fi signal in dBm, recorded at the start and end of each benchmark run.
`state` is `Idle`, `Running`, `Paused` or `Fault`. `seq` increases by 1 each heartbeat.

---

## 6. Delivery, acceptance, completion - three separate events

Never merged, never inferred from each other. Each is logged with its own timestamp.

| Event | Question it answers | Who observes it | TCP / serial | MQTT | Modbus |
|---|---|---|---|---|---|
| **1 Delivery** | Did the bytes arrive? | the sender, from the transport | write finished and (TCP) no error; serial write finished | QoS 1: PUBACK from broker (only means the *broker* has it); QoS 0: publish handed to the socket | FC16 write response is success |
| **2 Acceptance** | Did the receiver parse, validate and agree to act? | receiving application, reported by `ack` | `ack` message | `ack` message on the ack topic | `ACK_SEQ` = my REQ_SEQ with `ACK_STATUS` = accepted |
| **3 Completion** | Is the work finished, with the result? | receiving application, reported by `result`/`done` | `result` / `done` message | same, on the result topic | `DONE_SEQ` = my REQ_SEQ (+ verdict registers) |

Consequences:
- Delivery never counts as completion. A Modbus write that succeeded, or a QoS 1 PUBACK, says nothing about whether the part was inspected.
- A job can be delivered but rejected; or accepted but never completed (timeout -> retry/Fault).
- Only a `result` whose `job_id` matches a job the gateway is waiting for is a completion. Anything else is a stale or duplicate result and is logged and dropped.

## 7. Heartbeats and stale data

| Item | Value *(default)* |
|---|---|
| Heartbeat period (A and B, to gateway) | 1 s |
| Device considered **disconnected** | no heartbeat for 3 s (3 missed) |
| Acknowledgement deadline | 1 s per try |
| Retries | 3 more tries after the first send (4 sends total), same id each time |
| Completion deadline | inspect_ms + 5 s |
| **Maximum result age** | a result that arrives more than 10 s after its job was sent is stale: logged, dropped, never counted |

When a device is disconnected, or retries are used up, the gateway enters the **safe state**: state `Fault` (production stops), the job stays "unfinished" and is not counted as accepted/rejected, and the operator is told. A result is only accepted if its `job_id` is currently outstanding; a late or repeated result for an old job can never become new data. Gateway MQTT status also carries the age of the last heartbeat so the operator can see stale devices.
On the Modbus path, heartbeat is the `HB_COUNTER` input register: the gateway polls it, and a counter that stops changing for 3 s means disconnected.

## 8. Ids, duplicates, retries

- One id per command/job, kept unchanged on every protocol hop and every retry.
- The receiver keeps a table of the last 32 ids it has seen (separate for cmd_id and job_id) and what it answered.
- Same id again: **do not execute again.** Re-send the same `ack` (with `"dup":true`) and, if the job is finished, re-send the same `result`. This makes retries safe.
- The gateway retries (same id) when no `ack` arrives within 1 s, up to 3 retries, then goes to Fault.
- Ids are never reused within a gateway run.

---

## 9. MQTT

Broker: Mosquitto on the gateway PC, port 1883, `allow_anonymous false`, passwords in a git-ignored file, topic permissions in `mosquitto/acl`. Payloads are the JSON of section 5 unless stated. Topic prefix `s7/`.

### Users (for the ACL)

| User | May publish | May subscribe |
|---|---|---|
| `gateway` | `s7/op/ack`, `s7/gw/#`, `s7/b/job`, `s7/b/cmd`, `s7/a/cmd`, `s7/bench/b/req/#` | `s7/op/cmd`, `s7/a/#`, `s7/b/#`, `s7/bench/b/resp/#` |
| `station_a` | `s7/a/part`, `s7/a/ack`, `s7/a/hb` | `s7/a/cmd` |
| `station_b` | `s7/b/ack`, `s7/b/result`, `s7/b/hb`, `s7/b/online`, `s7/bench/b/resp/#` | `s7/b/job`, `s7/b/cmd`, `s7/bench/b/req/#` |
| `operator` | `s7/op/cmd` | `s7/gw/#`, `s7/op/ack` |
| `viewer` | nothing | `s7/gw/#` |

(Station A talks to the gateway over USB serial in the final design; its MQTT rows exist only if we choose to use them. The `s7/a/*` topics are listed so the ACL is complete.)
Station B logs in as `station_b` for the MQTT benchmark (made with `python mosquitto/make_users.py --add station_b`, which also writes B's git-ignored `secrets.h`). Its production messages still use TCP port 5000.
The broker runs with `set_tcp_nodelay true` (`mosquitto/mosquitto.conf`). Without it, the broker's small back-to-back packets (a PUBACK, then the forwarded answer) waited for Windows' delayed ACK and QoS 1 round trips grew by about 200 ms (seen in a development run on 2026-12-24, before the setting was added).

### Topics

| Topic | Direction | QoS | Retained | Content |
|---|---|---|---|---|
| `s7/op/cmd` | operator -> gateway | 1 | no | operator command (below) |
| `s7/op/ack` | gateway -> operator | 1 | no | `ack` / `done` for each operator command, by `cmd_id` |
| `s7/gw/status` | gateway -> all | 1 | **yes** | state, batch counts, queue, device connectivity |
| `s7/gw/online` | gateway -> all | 1 | **yes** | `online`; Last Will `offline` |
| `s7/gw/event` | gateway -> all | 0 | no | one JSON per completed part and per fault |
| `s7/b/job` | gateway -> B | 1 | no | `job` (designed, **not used**: production stays on TCP) |
| `s7/b/cmd` | gateway -> B | 1 | no | `set_rule`, `set_inspect_ms` (designed, **not used**) |
| `s7/b/ack` | B -> gateway | 1 | no | `ack` (acceptance) (designed, **not used**) |
| `s7/b/result` | B -> gateway | 1 | no | `result` / `done` (completion) (designed, **not used**) |
| `s7/b/hb` | B -> gateway | 0 | no | `hb` every 1 s (designed, **not used**: B's heartbeat goes over TCP) |
| `s7/a/cmd`, `s7/a/part`, `s7/a/ack`, `s7/a/hb`, `s7/a/online` | same pattern for A | | | only if A uses MQTT |
| `s7/bench/b/req/q0`, `s7/bench/b/req/q1` | gateway -> B | 0 / 1 | no | raw ATR bytes (benchmark) |
| `s7/bench/b/resp/q0`, `s7/bench/b/resp/q1` | B -> gateway | 0 / 1 | no | raw ATR echo or NAK bytes |
| `s7/b/online` | B -> all | 1 | **yes** | `online`; Last Will `offline` (B's MQTT session, used by the MQTT benchmark) |

**Production link decision (Milestone 2):** jobs, commands and B's heartbeat stay on the custom TCP link (port 5000). The `s7/b/job`, `cmd`, `ack`, `result`, `hb` and `s7/a/*` topics were designed so the ACL is complete, but they are not used. The justification with our benchmark data is in the report (`docs/report/MCT431_M2_Report.docx`, section 10).

For the benchmark, publisher and subscriber both use the QoS under test (the delivered QoS is the lower of the two). There is one topic pair per QoS because the ESP32 MQTT library does not tell B the QoS of a received message; B answers `.../q1` at QoS 1 and `.../q0` at QoS 0. The response time is measured when the **gateway application** receives B's answer, with `time.perf_counter`; the broker's PUBACK is not used as the response (it is recorded separately as "delivery").

### Operator command (`s7/op/cmd`)

```
{"v":1,"cmd_id":501,"token":"<shared secret>","action":"start","target":20,"cycle_ms":500,"inspect_ms":300,"N":7,"K":3}
```

| action | fields | effect |
|---|---|---|
| `set_mode` | `mode`: `production` or `benchmark` | Req. I |
| `start` | `target` 1..65535, `cycle_ms` 10..60000, `inspect_ms` 0..60000, `N` 1..65535, `K` 0..65535 | start a batch |
| `pause`, `resume`, `stop` | - | state change |
| `bench_run` | `protocol` (`serial`, `tcp`, `udp`, `mqtt_qos0`, `mqtt_qos1`, `modbus`), `payload_len` 16/64/128, `rate` 1..200 msg/s, `count` 1..10000, `fault` (`none`, `omit`, `duplicate`, `corrupt`, `disconnect`) | one benchmark run (Benchmarking mode, Idle) |
| `bench_matrix` | `preset` (`normal`, `fault`, `smoke`, `smoke_fault`), `campaign` (1-40 of `A-Z a-z 0-9 _ -`) | start or resume a whole test matrix (`docs/benchmark.md`) |
| `bench_stop` | - | stop the benchmark after the current message (that run is not saved) |

**Authentication and validation, two layers:**
1. **Broker:** a client must log in with user + password, and the ACL only lets `operator` publish to `s7/op/cmd`. Wrong login: connection refused. Not allowed on a topic: the broker drops the publish. Both are recorded in the Mosquitto log.
2. **Gateway:** every command must have the correct `token` (a shared secret kept in the git-ignored gateway config), a unique `cmd_id`, a known `action`, and all fields in range, and the action must be legal in the current state. A command that fails is **not executed**, an `ack` with `status":"rejected"` and `reason` (`unauthorized`, `bad_json`, `bad_field`, `out_of_range`, `bad_state`, ...) is published on `s7/op/ack`, and a line is written to the gateway log (time, reason, raw text cut to 200 bytes, never the token).
**Answer (`s7/op/ack`)**, one per command, published after the gateway has carried the command out (for `start`: after A and B confirmed it):
```
{"v":1,"type":"ack","status":"accepted","state":"Running","cmd_id":501}
{"v":1,"type":"ack","status":"rejected","reason":"unauthorized","detail":"missing or wrong token","state":"Idle","cmd_id":502}
{"v":1,"type":"ack","status":"accepted","state":"Running","cmd_id":501,"dup":true}
```
A command that is not valid JSON has no readable `cmd_id`, so its ack has none. The same `cmd_id` again is answered again with `"dup":true` and is **not executed again** (the last 256 ids are remembered; a rejected command's id is remembered too, so a corrected command needs a new `cmd_id`). A wrong token is never remembered.
Changing N, K or the times while a batch runs is **not** implemented: they are sent with `start`.

**Operator web page (same checks, no token):** `POST /api/<action>` with a JSON body and `Content-Type: application/json`, actions `set_mode`, `start`, `pause`, `resume`, `stop`; `GET /api/status`; `GET /ws` (WebSocket, status every change and every 1 s, plus `part_result` and `fault` events). HTTP codes: 200 accepted, 400 bad_json/bad_type/bad_field/out_of_range, 409 bad_state, 415 wrong content type, 503 device_not_ready/device_error. The page has **no login**: anyone who can reach port 8080 can use it. The firewall rule limits that to the hotspot (`docs/operator_interface.md`).
**Logs:** every operator command, accepted or rejected, from MQTT or HTTP, is one line in `results/logs/<time>_operator_cmds.jsonl` (time, source, who, action, cmd_id, status, reason, raw text cut to 200 characters with the token replaced by `***`). The broker's own refusals (wrong password, ACL) are in `mosquitto/mosquitto.log`.
Limits to state honestly: MQTT here runs without TLS, so the password and token travel in clear text on our own hotspot; this is "basic" access control, not strong security.

### Gateway status (`s7/gw/status`, retained, published on every change and every 1 s)

```
{"v":1,"state":"Running","mode":"production","batch":{"target":20,"produced":12,"inspected":10,"accepted":8,"rejected":2},
 "queue":{"depth":3,"capacity":16},"a":{"conn":true,"hb_age_ms":420},"b":{"conn":true,"hb_age_ms":310},"ts_ms":123456}
```

---

## 10. Modbus TCP register map (ESP32 B is the server, unit id 1)

Used by the benchmark. **Not used for production:** the benchmark showed that the custom TCP link is the better production link (report, section 10). The production part of this map (types 1-3) is the design we would use; it is not implemented on B. Gateway = client. Addresses are 0-based protocol addresses. Each register is 16 bits; 32-bit values use two registers, **high word first**.
The server (ESP32 B) looks at the request block in its main loop, one request at a time, so a single "write multiple registers" request is seen as a whole (no half-written block).

### 10.1 Holding registers (gateway writes, function 16; B may be read with function 3)

| Addr | Name | Meaning |
|---|---|---|
| 0 | `REQ_SEQ` | request sequence number 1..65535 (0 = none). **New number = new request.** Written in the same FC16 as the rest of the block |
| 1 | `REQ_TYPE` | 1 `JOB`, 2 `SET_RULE`, 3 `SET_INSPECT_MS`, 4 `BENCH` |
| 2-3 | `JOB_ID` | u32 (for JOB; for commands: the `cmd_id`) |
| 4-5 | `PART_ID` | u32 (JOB only) |
| 6 | `ARG1` | N (SET_RULE) or ms (SET_INSPECT_MS) |
| 7 | `ARG2` | K (SET_RULE) |
| 8 | `REQ_CRC` | CRC-16 over registers 1..7 (14 bytes, big-endian) |
| 16 | `BENCH_LEN` | ATR length in bytes (26, 74 or 138); BENCH only |
| 17-85 | `BENCH_DATA` | the ATR, two bytes per register, first byte in the high half; odd tail not possible (all sizes even) |

A JOB/command is sent with one FC16 write of registers 0..8. A benchmark request is one FC16 write of registers 0..85 (REQ_TYPE 4, registers 2-7 zero, REQ_CRC valid, BENCH_LEN and data filled).

### 10.2 Input registers (B writes, gateway reads, function 4)

| Addr | Name | Meaning |
|---|---|---|
| 0 | `ACK_SEQ` | the `REQ_SEQ` B last looked at (parsed and judged) |
| 1 | `ACK_STATUS` | 0 none, 1 accepted, 2 rejected |
| 2 | `REJECT_REASON` | 0 none, 1 bad_crc, 2 bad_type, 3 bad_field, 4 out_of_range, 5 no_rule, 6 busy |
| 3 | `DONE_SEQ` | the `REQ_SEQ` whose work is **finished** (0 = none yet) |
| 4-5 | `DONE_ID` | the `job_id`/`cmd_id` that was finished |
| 6-7 | `DONE_PART_ID` | part inspected (JOB only) |
| 8 | `VERDICT` | 0 none, 1 PASS, 2 FAIL (JOB only; computed on B) |
| 9 | `RES_CRC` | CRC-16 over registers 0..8 |
| 10 | `HB_COUNTER` | +1 every second (heartbeat) |
| 11 | `B_STATE` | 0 Idle, 1 Running, 2 Paused, 3 Fault |
| 12-13 | `UPTIME_S` | u32 seconds since boot |
| 14 | `RULE_SET` | 1 if N and K have been received |
| 15 | `BUSY` | 1 while a job is being inspected |
| 16 | `RESP_LEN` | benchmark response length in bytes (echo or 9-byte NAK) |
| 17-85 | `RESP_DATA` | benchmark response bytes, same packing as BENCH_DATA; a 9-byte NAK fills 5 registers, the last low byte is 0 |

### 10.3 Handshake (maps to the three events)

1. **Delivery:** gateway writes the request block with a new `REQ_SEQ`. The FC16 response says "success" -> *delivered*. This is **not** completion.
2. **Acceptance:** gateway reads input registers 0..9 (FC4). Wait until `ACK_SEQ == REQ_SEQ`. `ACK_STATUS` 1 = accepted, 2 = rejected (with reason). B updates this when it has validated REQ_CRC, type and fields.
3. **Completion:** gateway keeps reading until `DONE_SEQ == REQ_SEQ` **and** `DONE_ID == the id it sent` (jobs: also `DONE_PART_ID`), and `RES_CRC` is correct. Then `VERDICT` is the result.
   Old values stay in the registers after a request, so a read that does not match the current `REQ_SEQ` is **stale** and must be ignored. Never accept a verdict just because the register is non-zero.
4. **Timeouts/retries:** if no acceptance in 1 s, write the **same block again with the same REQ_SEQ and id** (up to 3 retries). B sees the same `REQ_SEQ` again, does not run it twice, and leaves ACK/DONE as they are (duplicate prevention). If `REQ_SEQ` is the same but `JOB_ID` differs, B rejects it (`bad_field`).
5. Next request uses `REQ_SEQ + 1` (wrapping 65535 -> 1). `job_id` still keeps being unique even after the sequence wraps.
6. Poll rate while waiting: about every 10 ms *(default)*; each read counts as one transaction in the benchmark's transaction count.

**Implemented on B so far:** REQ_TYPE 4 (BENCH) only. Types 1-3 are answered with acceptance *rejected*, `REJECT_REASON` 2 (`bad_type`): production jobs use the TCP link, which was chosen for production (report, section 10). A wrong `REQ_CRC` gives reason 1, a wrong `BENCH_LEN` reason 3.
**Gateway side:** before its first request on a new connection, the gateway reads `ACK_SEQ` and `DONE_SEQ` and starts at the next number, so its first `REQ_SEQ` can never equal one B has already answered (B would treat it as a duplicate and leave the old answer in place). The benchmark client is pymodbus 3.17's `ModbusTcpClient` switched to its plain-socket code path (`_run_async = False`): the default path runs an async client on a hidden thread, which would put a thread hand-off inside every measured transaction and does not expose the socket for TCP_NODELAY.

For the benchmark (`REQ_TYPE` 4): B checks the ATR (section 2), writes the echo (or NAK) to `RESP_DATA`/`RESP_LEN`, then sets `ACK_SEQ`, `ACK_STATUS` and finally `DONE_SEQ` last. The gateway reads RESP_LEN + RESP_DATA after `DONE_SEQ == REQ_SEQ`, and measures the time from just before the write to the end of the read that returned the matching response.

---

## 11. Ports and endpoints *(defaults, set in config)*

| Link | Endpoint | Content |
|---|---|---|
| USB serial A (115200 baud for now; benchmark may change it and must record it) | COM port | SLIP frames: JSON messages and ATR |
| TCP B production | B:5000 | length-framed JSON |
| TCP B benchmark | B:5001 | length-framed ATR |
| UDP B benchmark | B:5002 | one ATR per datagram |
| Modbus TCP B | B:502, unit 1 | section 10 |
| MQTT broker | gateway PC:1883 | section 9 |
| HTTP / WebSocket (operator UI) | gateway PC:8080 | Start/Pause/Resume/Stop + live status |
