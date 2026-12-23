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

Using the page: type batch size, cycle time, inspection time, **N and K** (left empty on purpose: the examiner gives them), press **Start**. Status updates by itself. In Fault the page shows the reason; **Stop** acknowledges it. Mode can only change while Idle. **Benchmarking is a placeholder**: Start is refused in that mode until the next phase.

## Tests
### A. Security test (needs the broker and the gateway running; devices not needed)
```
python bench\mqtt_operator_test.py
```
20 steps: bad password, no login, forbidden topics (layer 1), wrong token, no token, broken JSON, N out of range, wrong type, missing field, unknown action, pause while Idle, repeated `cmd_id`, benchmark placeholder (layer 2). Expected last line: `20/20 checks passed.`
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

## MQTT by hand (optional, second laptop)
With any MQTT client, server `192.168.137.1` port `1883`:
- user `viewer` can only **read** `s7/gw/#` (status, events). Try: `mosquitto_sub -h 192.168.137.1 -u viewer -P <password from secrets.json> -t "s7/gw/#" -v`
- user `operator` may publish to `s7/op/cmd` and read `s7/op/ack`. Command example: `{"v":1,"cmd_id":1,"token":"<token from secrets.json>","action":"pause"}`. Use a **new** `cmd_id` for every command.
