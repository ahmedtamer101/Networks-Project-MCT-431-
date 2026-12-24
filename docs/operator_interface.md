# Operator interface: web page + MQTT (setup, run, test)

What you get: a web page (Start / Pause / Resume / Stop, batch size, N, K, cycle time, inspection time, Production or Benchmarking mode, live status) and the same commands over MQTT with a username, a password, a topic access list and a secret token. Wrong or broken commands are refused and written to a log.
Message details: `docs/messages.md` section 9. How it behaves: `docs/policies.md`.

## How the security works (two layers)
| Layer | Who checks | What it stops | Where you see it |
|---|---|---|---|
| 1 Broker (Mosquitto) | username + password, then the access list (`mosquitto/acl`) | wrong or no login; a user writing to a topic it may not use | `mosquitto/mosquitto.log` |
| 2 Gateway (our Python) | the secret **token**, JSON format, field types and ranges, legal state, repeated `cmd_id` | wrong/missing token, broken JSON, bad numbers, `pause` while Idle, a command sent twice | `results/logs/<time>_operator_cmds.jsonl` and the console |

Honest limits: no TLS, so the password and token travel as plain text on our own hotspot. The web page has no login (the firewall rule below only lets the hotspot reach it). This is basic access control, not strong security.

## One-time setup (you do these once)

### 1. Make the passwords (nothing is printed)
From the repo root, normal PowerShell:
```
python mosquitto\make_users.py
```
Expected: `created mosquitto\passwd and gateway\secrets.json (users: gateway, operator, viewer). Passwords not shown.`
Both files are git-ignored. To read a password later, open `gateway\secrets.json` in the editor. A second run refuses to overwrite (add `--force` for new passwords; then restart the broker and gateway).

### 2. Free port 1883 (Administrator PowerShell)
Windows already runs a Mosquitto *service* on port 1883 with no passwords. Our broker needs that port, so stop the service and stop it from starting at boot:
```
Stop-Service mosquitto
Set-Service mosquitto -StartupType Manual
```
Undo any time: `Set-Service mosquitto -StartupType Automatic; Start-Service mosquitto`.
(Open an Administrator PowerShell: Start menu, type `powershell`, right-click, Run as administrator.)

### 3. Firewall rules (same Administrator PowerShell)
What they do: let other computers **on the hotspot only** (`192.168.137.0/24`) connect to this PC on port 8080 (web page) and 1883 (MQTT). Your home Wi-Fi and everything else stay blocked.
```
New-NetFirewallRule -DisplayName "S7 gateway web 8080" -Direction Inbound -Protocol TCP -LocalPort 8080 -RemoteAddress 192.168.137.0/24 -Profile Any -Action Allow
New-NetFirewallRule -DisplayName "S7 mosquitto 1883" -Direction Inbound -Protocol TCP -LocalPort 1883 -RemoteAddress 192.168.137.0/24 -Profile Any -Action Allow
```
Check: `Get-NetFirewallRule -DisplayName "S7*" | Select DisplayName,Enabled`  (two rows, Enabled = True).
Remove later: `Remove-NetFirewallRule -DisplayName "S7*"`.
If Windows pops up "allow Python / Mosquitto through the firewall?", press Cancel for Public networks; our rules are the ones that count.

## Every time you run it
Open three normal PowerShell windows in the repo root (`d:\s7\networks\project`).

**Window 1: broker**
```
& "C:\Program Files\mosquitto\mosquitto.exe" -c mosquitto/mosquitto.conf -v
```
Expected: lines like `Opening ipv4 listen socket on port 1883.` Leave it open.

**Window 2: gateway** (hotspot On, A on USB, B powered)
```
cd gateway
python -m s7gw.server --serial COM6 --b-host station-b.local
```
Expected: `web page: http://localhost:8080`, `MQTT: connected to 127.0.0.1:1883`, then `A connected (heartbeat OK)` and `B connected (heartbeat OK)`.
If the ports changed, check `pio device list`. If `station-b.local` does not resolve, use B's IP from its serial boot text (`--b-host 192.168.137.x`).

**Window 3: tests** (below). Stop things with Ctrl+C in each window.

## Open the page
- On this PC: `http://localhost:8080`
- On the **second laptop**:
  1. Join the hotspot Wi-Fi of this PC (name and password: Settings > Network & internet > Mobile hotspot).
  2. Open a browser and type `http://192.168.137.1:8080`
  3. Not loading? On the laptop run `Test-NetConnection 192.168.137.1 -Port 8080`. `TcpTestSucceeded : True` = network and firewall are fine (then check the gateway window). `False` = firewall rule missing, hotspot Off, or the laptop is not on the hotspot.
  4. The top right of the page says `live` when the WebSocket works.

Using the page: type batch size, cycle time, inspection time, **N and K** (left empty on purpose: the examiner gives them), press **Start**. Status updates by itself. In Fault the page shows the reason; **Stop** acknowledges it. Mode can only change while Idle and while no benchmark runs. In **Benchmarking** mode the batch form is replaced by the benchmark panel (one run, or a whole resumable matrix) and a live benchmark table; production Start is refused in that mode. See `docs/benchmark.md`.

What the page shows (made to be readable on a projector, 1280x720 and up; it loads nothing from the internet):
- **Line state**: a large Idle / Running / Paused / Fault block (grey / green / amber / red, each with its own symbol, so it does not rely on colour alone). It shows the fault reason and, at the end of a batch, the final accepted and rejected counts.
- **Batch counts**: produced, inspected, accepted (PASS) and rejected (FAIL), plus a bar with the PASS/FAIL share.
- **Station A and B cards**: Connected, STALE (no heartbeat for more than 3 s, with the age) or Not connected; also the cycle time, inspection time and N, K of the running batch.
- **Inspection queue**: level against capacity, a "FULL: production blocked" flag (the full-queue policy), and the level over the last 2 minutes.
- **Results by part**: one box per part. PASS is green; FAIL is red with an ✕; waiting parts are blue. Below it is the list of rejected part ids, which the examiner can compare with the N, K rule. Results that arrived before the page was opened are counted but shown grey.
- **Event log**: part results, state changes, station connect/stale, queue full, the answer to each command the page sent (accepted or rejected, with the reason), benchmark runs finished. Results can be hidden with the "part results" box.
- If the WebSocket to the gateway drops, a red banner says the values are old, the dashboard is greyed out and the stations show "Unknown" until it reconnects.

## Tests
### A. Security test (needs the broker and the gateway running; devices not needed)
```
python bench\mqtt_operator_test.py
```
20 steps: bad password, no login, forbidden topics (layer 1), wrong token, no token, broken JSON, N out of range, wrong type, missing field, unknown action, pause while Idle, repeated `cmd_id`, start refused in benchmark mode (layer 2). Expected last line: `20/20 checks passed.`
Evidence saved by the test and the server (each run has a time stamp):
- `results/logs/<time>_mqtt_operator_test.json` (what each step expected and saw; no passwords)
- `results/logs/<time>_mosquitto_excerpt.log` (the broker's refusals during the test)
- `results/logs/<time>_operator_cmds.jsonl` (the gateway's log of every command; rejected ones have `"status":"rejected"` and a `reason`)

### B. Real batch from the page (needs A, B, hotspot)
Start 20 parts, cycle 500, inspect 300, any N and K. Watch the counters, press Pause and Resume, wait for the end: the state returns to Idle and shows the final accepted/rejected numbers. Check the log: `python bench\verify_run.py results\logs\<time>_gateway.jsonl`.

### C. Same from the second laptop
Open the page on the laptop and press Pause/Resume there; the PC's browser follows live.

### D. Unit tests (no hardware)
```
python -I -m unittest discover -s gateway/tests -t gateway -v
```

### E. The page with fake data (no boards, no COM ports, no broker)
```
python -I bench\dashboard_demo.py
```
Open `http://127.0.0.1:8090` (it listens on this PC only, on port 8090, so it never clashes with the real gateway on 8080). The page, its HTTP/WebSocket routes and the command checks are the real ones; the gateway behind them is a simulation. Verdicts and benchmark numbers are **random**: they are not measurements, are never written to a file, and the page shows a yellow "DEMO - FAKE DATA" banner the whole time. Do not use its screenshots as evidence. To try the fault displays, in a second window: `curl -X POST http://127.0.0.1:8090/demo/b_silent` (B stops its heartbeats, so a running batch goes to Fault), `.../demo/heal`, `.../demo/fault`.

## MQTT by hand (optional, second laptop)
With any MQTT client, server `192.168.137.1` port `1883`:
- user `viewer` can only **read** `s7/gw/#` (status, events). Try: `mosquitto_sub -h 192.168.137.1 -u viewer -P <password from secrets.json> -t "s7/gw/#" -v`
- user `operator` may publish to `s7/op/cmd` and read `s7/op/ack`. Command example: `{"v":1,"cmd_id":1,"token":"<token from secrets.json>","action":"pause"}`. Use a **new** `cmd_id` for every command.

## Test record (2026-12-24, real boards, real broker, hotspot)
Everything below ran once, with the page driven by hand. Files are in `results/logs/` with the prefix shown. The settings (cycle 500 ms, inspection 300 ms, N=7, K=3) were chosen by us; the examiner gives the real N and K at the demo.
`python bench/verify_server_log.py results/logs/20261224_012747_gateway.jsonl` re-checks every verdict from B's own N and K echo, the counts, the three events per job, and the pauses (`20261224_012747_server_verify.json`).

| Test | Result | Evidence |
|---|---|---|
| MQTT security, 20 steps | 20/20 passed. Broker refused a wrong password, a login with no password, a `viewer` publish to `s7/op/cmd`, an `operator` publish to `s7/b/job`. Gateway rejected and logged wrong token, no token, broken JSON, N out of range, wrong type, missing field, unknown action, `pause` while Idle, start in benchmark mode; a repeated `cmd_id` ran once. | `20261224_012756_mqtt_operator_test.json`, `20261224_012756_mosquitto_excerpt.log`, `20261224_012747_operator_cmds.jsonl` (rejected rows) |
| Batch 1 from the page on the PC: 20 parts | 17 PASS, 3 FAIL. **FAIL = parts 4, 11, 18**, as the rule gives for N=7, K=3. 20 results, none missing, no retries, no duplicates. Took 10.4 s. | `20261224_012747_gateway.jsonl`, `..._server_verify.json` |
| Batch 2: 200 parts, paused twice from the PC and the second laptop | 171 PASS, 29 FAIL (parts 4, 11, 18, ... every 7th, last is 200). Pause 1 lasted 12.5 s (PC), pause 2 lasted 6.1 s (second laptop, 192.168.137.216). During both: no job sent to B, no new part from A. Took 118.4 s, so about 18.6 s of it was pause. | same files; the laptop's address is in the `who` field of `..._operator_cmds.jsonl` |
| Second laptop | Opened the page, WebSocket connected (2 clients), Pause and Resume accepted. | `..._server_console.txt`, `..._operator_cmds.jsonl` |

What the page tests do **not** prove: nobody recorded the browser screen, so what the page looked like is not in the evidence; only what the gateway received and did is.

### New dashboard, real batch (2026-12-24 07:34, real boards, real broker, hotspot)
Page from the `bonus-dashboard` merge (`b48f4a7`); firmware `75c16fa` on A and B (from their heartbeats). Started by hand from the page in the browser on this PC (`who` = 127.0.0.1); a second browser (192.168.137.216) was also connected.

| Test | Result | Evidence |
|---|---|---|
| 20 parts, cycle 500 ms, inspection 300 ms, N=7, K=3 | 17 PASS, 3 FAIL. **FAIL = parts 4, 11, 18** (jobs 6396, 6403, 6410), as the rule gives. Job ids 6393..6412. Took 10.35 s. `verify_server_log.py`: all 6 checks OK (one result per job, every verdict matches the rule with B's own N/K echo, counts add up, delivery + acceptance + completion once per job with no retry, no duplicate results). | `results/logs/20261224_073228_gateway.jsonl`, `..._operator_cmds.jsonl`, `..._server_verify.json`, `..._server_console.txt` |

Found in this test and fixed: a page opened **after** a batch shows the counts correctly but cannot know the individual results (they are only pushed live). It said "Rejected part ids: none yet" next to 3 rejected parts. It now says the ids are not known on that page and points to the count. Again, nobody recorded the operator's screen; the gateway log is the evidence.

### Fixed (2026-12-24, see `docs/benchmark.md`): junk bytes when the USB serial port is opened
The gateway now throws away what the port holds right after opening (plus anything arriving in the first 0.1 s) and logs how many bytes that was (`port_open` event, `discarded_bytes`). Junk that still arrives is logged as a **count**: at most one `junk` line per second with the number of pieces, the reasons and one sample, instead of one line per piece. The original description, kept for the record:
Both gateway starts today (and the committed pause test `20261224_011111_prod_pause.jsonl`) logged thousands of `serial junk` records within the first 0.57 s after COM6 opened: 6,151 copies of the 17 bytes `,"state":"Idle"}` and 49 copies of the first 32 bytes of A's heartbeat, 6,200 records in all, before any real heartbeat arrived. That is about 100 KB in half a second, which a 115200-baud line cannot carry (about 11 KB/s), so it is not data from A. A plain read of the same port (A sends one clean 81-byte heartbeat per second) showed no junk, and 8 later opens of the gateway's serial code showed none either. So it happens only sometimes. Likely cause (not proven): the Windows driver of the CP210x USB bridge returns stale buffer contents right after the port opens. Effect: none on results. Every piece failed the JSON check, was counted as junk and never trusted. Side effect: it makes the gateway log about 90% junk. Not fixed yet.
