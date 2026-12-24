# Wireless firmware update (OTA) of station B, bonus feature

Station B can get new firmware over the hotspot Wi-Fi, protected by a password. Station A is not changed (it stays on USB).
Files: `firmware/station_b/src/ota.cpp` / `ota.h`, `firmware/station_b/platformio.ini` (env `ota`), `firmware/station_b/ota_auth.py`, `firmware/station_b/make_ota_pass.py`.

## How it works
- B uses `ArduinoOTA` from the ESP32 Arduino core. B listens on **UDP 3232**. The PC (`espota.py`, started by PlatformIO) sends an invitation there. B answers with a random challenge. The PC answers with a value made from the password (PBKDF2-HMAC-SHA256). The password itself never travels over Wi-Fi.
- If the answer is right, **B opens a TCP connection back to the PC on port 3233** and downloads the new image into the *other* app slot of its flash (`app0` / `app1`). B checks the image (MD5 of the whole file), switches slots and reboots. If anything fails, the old firmware keeps running.
- OTA is **only compiled in when `include/secrets.h` defines `OTA_PASS`**. Without it, B builds and behaves exactly as before and prints `OTA: OFF`. Passwords shorter than 12 characters stop the build.

## Why production and benchmark behaviour stay the same
| Concern | What the code does |
|---|---|
| CPU time | OTA has its own FreeRTOS task on **core 0**, priority 1. Production (`loop()`) and the benchmark task run on **core 1**, as before. The slow password check (10,000 PBKDF2 rounds) runs only in the OTA task. |
| Message formats, ports, timings | Unchanged. No production or benchmark file other than `main.cpp` is touched, and `main.cpp` only gets `otaStart()` in `setup()` and one `if (otaActive)` block at the top of `loop()`. `bench.cpp` is not changed. |
| Wi-Fi power save, TCP_NODELAY | Unchanged (`WiFi.setSleep(false)`, `setNoDelay(true)`). |
| mDNS name | Still `station-b.local`. ArduinoOTA's own mDNS start is switched off; B only adds the OTA service to the existing mDNS. |
| An update in the middle of an inspection | The OTA task does not even look at invitations while B is inspecting a part (`prodBusy`). |
| An update during a batch | When the download starts, `loop()` closes the production TCP link and refuses new connections until the reboot. The gateway sees B disconnect and goes to **Fault** (unfinished jobs are not counted, `docs/policies.md`). B never inspects while its flash is being rewritten. **Rule: only update B while the gateway is Idle or stopped.** |
| Password guessing | A wrong password is logged on B's serial port (`OTA: REJECTED, wrong password`) and the OTA task then ignores invitations for 5 s. |
| Normal commands | `pio run` and `pio run -t upload` still build and flash over **USB (COM5)**. OTA is used only with `-e ota`. |

The table above is the design; it was not separately measured (the OTA task's CPU use was not timed). The test record at the end shows a normal batch passing on the OTA firmware. The firmware commit changes, so B's heartbeat `fw` value will be different from the one in the benchmark CSVs; those CSVs were taken with the earlier firmware and stay valid for it.

## Honest limits
- The password protects *who may start* an update. The image itself travels as plain TCP on our own hotspot, and it is not signed. This is basic access control, like the MQTT login.
- The password is stored in the firmware and in `include/secrets.h` (git-ignored, never committed, never printed). Anyone who can read that file, or the board's flash, has it.
- Not printed anywhere: `make_ota_pass.py` does not show it, `ota_auth.py` passes it to `espota.py` as `--auth`, PlatformIO shows only `Uploading ...`, and espota logs it as `<redacted>`. **Never run the OTA upload with `-v`**: verbose mode prints the whole command line, password included.

## Windows firewall (one time, Administrator PowerShell)
B connects back to the PC on TCP 3233, which is an *incoming* connection, so Windows blocks it without a rule. The PC's packet to B's UDP 3232 is outgoing, and B's UDP answer is a reply, so those need no rule.
```
New-NetFirewallRule -DisplayName "S7 ESP32 OTA 3233" -Direction Inbound -Protocol TCP -LocalPort 3233 -RemoteAddress 192.168.137.0/24 -Profile Any -Action Allow
```
Check: `Get-NetFirewallRule -DisplayName "S7 ESP32 OTA*" | Select DisplayName,Enabled` (one row, Enabled = True).
It uses the same `S7` name prefix as the rules in `docs/operator_interface.md`, so `Remove-NetFirewallRule -DisplayName "S7*"` removes it too.
If Windows asks "allow Python through the firewall?" during an upload, press **Cancel** for Public networks; the rule above is the one that counts.
Without the rule, the upload fails after authentication and B prints `OTA: failed (connect back to the PC failed (firewall?))`.

## Test steps
Do these only when the boards are free (no benchmark or timing run active). Steps 1 to 6 run in `firmware\station_b`, except the serial logger in step 4; step 7 runs from the repo root. Fill in the test record at the end with what really happened.

**1. Password (no board needed).**
```
cd firmware\station_b
python make_ota_pass.py
```
Expected: `OTA_PASS added to include/secrets.h (24 characters, not shown).` It needs an existing `include/secrets.h` (Wi-Fi name and password); in a fresh worktree copy it from the main checkout first.
Check without showing it: `Select-String -Path include\secrets.h -Pattern '#define OTA_PASS' -Quiet` prints `True`.

**2. Firewall rule:** see above.

**3. Build both envs.**
```
pio run
pio run -e ota
```
Expected: `SUCCESS` for each. Note the `Flash: [...] xx.x%` line; it must stay below 100 % (each app slot is 1,280 KB on `esp32dev`).

**4. Upload once over USB** (B on COM5, check with `pio device list`).
```
pio run -t upload
```
Then, in a second window, log B's serial port to a file: `python bench\serial_log.py COM5 results\logs\<date>_<time>_ota_b_serial.txt 0` (from the repo root; stop with Ctrl+C at the end of step 7). Press B's **EN** (reset) button so the boot text is in the log.
Expected in the log: `station_b boot, firmware <commit>`, `Wi-Fi OK. IP=192.168.137.x ...`, `OTA: on, UDP port 3232, password required, running from app0`.

**5. Wrong password is refused** (B on the hotspot, gateway not running).
```
python "$env:USERPROFILE\.platformio\packages\framework-arduinoespressif32\tools\espota.py" -i station-b.local -P 3233 -a wrong-password-on-purpose -f .pio\build\ota\firmware.bin
```
Expected: espota reports authentication `FAIL` and exits with an error. B's log: `OTA: REJECTED, wrong password. Ignoring OTA for 5 s`. B keeps running (`running from app0`, no reboot).

**6. One wireless update** (wait 5 s after step 5; gateway Idle or not running).
```
pio run -e ota -t upload
```
Expected on the PC: authentication OK, an upload progress bar to 100 %, `SUCCESS`.
Expected in B's log, in this order: `OTA: update started, production stopped`, `OTA: update received and checked, rebooting`, then the boot text again with **`running from app1`**. The change from `app0` to `app1` is the proof that the image came over the air (a USB flash always starts from `app0`).
If `station-b.local` does not resolve, add `--upload-port 192.168.137.x` (B's IP from the log).

**7. Production batch after the update** (same settings as `run1_normal` in `docs/production_link.md`), from the repo root:
```
cd gateway
python -m s7gw --serial COM6 --b-host station-b.local --target 20 --cycle-ms 500 --inspect-ms 300 --N 7 --K 3
cd ..
python bench\verify_run.py results\logs\<that run>_gateway.jsonl
```
Expected: batch complete, 20 parts inspected. By the rule `(part_id + 3) mod 7 == 0`, parts 4, 11 and 18 should be FAIL and the other 17 PASS; `verify_run.py` says OK. B's heartbeats in the log show the new `fw` commit.

**8. Optional, update during a batch:** start a long batch, run step 6 while it runs. Expected: gateway goes to Fault when B closes the link, unfinished jobs are not counted, `stop` returns to Idle, and a new batch works after B reboots.

## Test record
Real boards, hotspot Wi-Fi, 2026-12-24. B's serial log for steps 4 to 6: `results/logs/20261224_074149_ota_b_serial.txt` (times are PC time).
| Step | Time | Firmware | Result | Evidence |
|---|---|---|---|---|
| 3 build | 07:39 | `0448d83` | Both envs SUCCESS. Flash 80.1 % (1,049,796 of 1,310,720 bytes), RAM 17.8 % | build output |
| 4 USB flash + boot | 07:41 | `0448d83` | Flashed on COM5 (MAC 38:18:2b:8b:b3:28). Boot: `OTA: on, UDP port 3232, password required, running from app0` | serial log 07:41:53-55 |
| 5 wrong password | 07:42 | `0448d83` | espota: `Authentication Failed`, exit code 1. B: `OTA: REJECTED, wrong password` twice (espota retries once with its older MD5 scheme; the retry was answered only after B's 5 s pause). No reboot | serial log 07:42:20, 07:42:26 |
| 6 wireless update | 07:42-07:43 | `0448d83` | espota: authenticated, 100 %, result `OK`, PlatformIO `SUCCESS` (24.7 s in all). B: `update started` 07:42:41.7, `received and checked, rebooting` 07:42:59.8, new boot 07:43:01.0, **`running from app1`** | serial log 07:42:41-07:43:02 |
| 7 production batch | 07:43 | B `0448d83`, A `75c16fa` | 20 parts, cycle 500 ms, inspect 300 ms, N=7 K=3: complete, 17 PASS, 3 FAIL (parts 4, 11, 18), 0 resends, queue never full. `bench/verify_run.py`: `VERIFY: OK` | `results/logs/20261224_074328_gateway.jsonl` |
| 8 update during a batch | | | Not run (optional) | |

Not checked here: the benchmark protocols were not re-run on this firmware; `bench.cpp` is unchanged. The `OTA: closing the production link` line did not appear in step 6 because the gateway was not connected at the time. During the batch the broker was not running, so B's MQTT benchmark responder kept retrying in the background, as in earlier firmware.
