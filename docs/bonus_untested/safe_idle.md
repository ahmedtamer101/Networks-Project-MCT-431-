# Safe idle and optional deep sleep (station B)

> **Safe idle: tested on the boards on 2026-12-24** (section 4) and switched **on** for station B.
> **Deep sleep: UNTESTED**, never built or run, switched off. Optional bonus, not part of the Milestone 2 report.

## 1. What it does

Station B goes into a **safe idle** state in two cases:

| Trigger | Condition | Default |
|---|---|---|
| Network drop | Wi-Fi down **or** no gateway TCP connection on port 5000 (with encryption on: no finished hello exchange) for `SAFE_IDLE_LINK_GRACE_MS` | 3 s (same as the gateway's `hb_timeout_s`) |
| Long inactivity | Gateway connected, B not busy, no `job` / `set_rule` / `set_inspect_ms` for `SAFE_IDLE_INACTIVE_MS` | 10 min |

When B enters safe idle it:
1. stops the job it is inspecting, if any. That job never gets a verdict, and a repeat of the same `job_id` is refused with reason `aborted`, so it is never inspected later (Req. VIII).
2. forgets N and K (`rule_set` becomes false), so no part is ever judged with an old rule.
3. refuses every new job with reason `safe_idle`.
4. sends `"state": "SafeIdle"` and `"safe_idle": "link_lost" | "inactive"` in its heartbeat.

B leaves safe idle **only** when a **new** `set_rule` (a `cmd_id` it has not seen) is applied. A repeated old `set_rule` is refused with `safe_idle` and does not re-arm B. The gateway already sends a fresh `set_rule` at every batch start, so normal use needs no gateway change.

What the gateway sees (no gateway code was changed for this):
- Network drop during a batch: the gateway already goes to Fault after 3 s without heartbeats. B's own safe idle is the matching safe action on the device side.
- A long pause (longer than 10 min): when the batch resumes, B refuses the next job (`safe_idle`) and the gateway goes to Fault, which is a safe stop. Start a new batch.
- An idle gateway: B shows `SafeIdle` until the next batch start, which re-arms it.

```mermaid
stateDiagram-v2
    [*] --> Normal
    Normal --> SafeIdle: link gone 3 s / no work 10 min
    SafeIdle --> Normal: NEW set_rule applied
    SafeIdle --> DeepSleep: (optional) no gateway + no benchmark traffic for 5 min
    DeepSleep --> [*]: timer wake = full reboot (RAM lost)
```

## 2. Optional deep sleep with timer wake

Only when `SAFE_IDLE_DEEP_SLEEP=1`. B goes to deep sleep only when **all** of these hold:
- no gateway connection, and B is in safe idle or Wi-Fi is down (also while still joining Wi-Fi at boot),
- for `DEEP_SLEEP_AFTER_MS` (5 min) after a normal power-on/reset, or `DEEP_SLEEP_AWAKE_WINDOW_MS` (60 s) after a timer wake,
- and no benchmark traffic in that time (the benchmark task records its last activity).

It sleeps `DEEP_SLEEP_S` (60 s). The timer wakes it, and a wake is a **full reboot**: Wi-Fi joins again, the rule and the duplicate tables are empty. The gateway notices the reboot (uptime goes backwards) and goes to Fault if a batch was active. That is its existing behaviour.

## 3. How to turn it on or off

Safe idle is **on**: `firmware/station_b/platformio.ini` has `-DSAFE_IDLE_ENABLE=1` under `build_flags`.
To turn it off, remove that line and flash B. Do not change `bonus_config.h`.

Extra switches, for testing only (deep sleep has never been built or run):

```ini
  -DSAFE_IDLE_DEEP_SLEEP=1
  -DSAFE_IDLE_INACTIVE_MS=30000UL
```

## 4. Test record (2026-12-24)

Station B with encryption and OTA on, gateway with `--encrypt-b`, N=7, K=3. Driver: `bench/safe_idle_tests.py`
(it ran from a scratch folder; only its repo path setting changed when it was copied). Logs: `results/logs/*safeidle*`
and the `*_gateway.jsonl` / `*_operator_cmds.jsonl` files of the same times.

| # | Test | Result |
|---|---|---|
| 1 | Safe idle off, 20-part batch, `verify_run.py` (firmware `2d77f58`, encryption on) | **pass**: 17 PASS, 3 FAIL, `VERIFY: OK` (`*_safeidle_t1_off*`) |
| 2 | Gateway server killed during a 5000 ms inspection | **pass**: B entered safe idle (`link_lost`) **3.17 s** after the kill (PC clock), job stopped before its verdict, no `VERDICT` line (`*_safeidle_2*`). The first run's timing check failed for a test-script reason: B did not print `Gateway disconnected`, which the script measured from |
| 3 | The old job id and the old `set_rule` id sent again | **pass**: job `rejected` `aborted`; `set_rule` `rejected` `safe_idle`. Sent by a test client with the real key (the real gateway never reuses an id) |
| 4 | Restart the server, start a new batch | **pass**: `SAFEIDLE leave`, 17 PASS, 3 FAIL |
| 5 | Built with `SAFE_IDLE_INACTIVE_MS=30000`, gateway left idle | **pass**: safe idle 30.0 s after the last job (B's clock); heartbeat `SafeIdle` / `inactive`, `rule_set` false |
| 6 | Deep sleep: hotspot off | **not run** (deep sleep off) |
| 7 | Deep sleep: benchmark with the production link closed | **not run** (deep sleep off) |
| N | Network drop: Windows hotspot switched off and on during a batch | **pass**: gateway Fault (`B link down`), B safe idle, B healthy again 13.5 s after the hotspot-on command returned (one measurement); Stop, new batch 17 PASS, 3 FAIL. The faulted batch counted 8 of 20 parts |
| P | Pause 8 s, Resume | **pass**: batch continued, 17 PASS, 3 FAIL, no safe idle |
| L | Pause 35 s on the 30 s build, Resume | **pass, as section 1 describes**: B refused the next job (`safe_idle`), gateway Fault; Stop, new batch 17 PASS, 3 FAIL |
| F | Default time again (firmware `fd30584`, labels only differ): boot log and a dashboard batch | **pass**: `inactivity 600000 ms, deep sleep off`; 17 PASS, 3 FAIL (`*_safeidle_boot*`, `*_safeidle_F*`) |

Tests 2-5, N, P and L ran on firmware `0a4bd77` (test 5 and L built with the 30 s time).

Not tested: the 10 minute default itself (only 30 s), deep sleep, a benchmark or an OTA update with safe idle on.
The operator page does not show `SafeIdle`.

## 5. Known limits (by design, not measured)

- Windows mobile hotspot can switch itself off when no device is connected ("power saving" setting). With deep sleep on, turn that off or the hotspot may be gone when B wakes.
- While B sleeps, the operator page shows B disconnected. Start a batch only when B is back.
- `RTC_DATA_ATTR` sleep counter survives deep sleep only, not a power cut.
