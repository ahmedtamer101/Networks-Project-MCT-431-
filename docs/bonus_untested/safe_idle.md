# Safe idle and optional deep sleep (station B)

> **UNTESTED.** Written on branch `bonus-untested`, never compiled, never flashed, never run. No results exist.
> Off by default. Not a working feature of Milestone 2 and must not be reported as one.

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

## 3. How to turn it on

In `firmware/station_b/platformio.ini`, add lines under `build_flags` (do not change `bonus_config.h`):

```ini
build_flags =
  !python ../git_rev.py
  -DSAFE_IDLE_ENABLE=1
  ; optional:
  -DSAFE_IDLE_DEEP_SLEEP=1
  ; shorter times for testing (example):
  -DSAFE_IDLE_INACTIVE_MS=30000UL
```

## 4. Test plan (not done yet)

| # | Test | Expected (to be checked) | Result |
|---|---|---|---|
| 1 | Build B with everything off and compare behaviour with master (one 20-part batch, N=7 K=3, `bench/verify_run.py`) | same as master | not run |
| 2 | ON: stop the gateway during a long inspection (`inspect_ms` 5000) | B log `SAFEIDLE enter (link_lost)` after about 3 s, `job=… stopped before its verdict`, no `VERDICT` line for it | not run |
| 3 | ON: restart the gateway, send the old job id again | ack `rejected`, reason `aborted` | not run |
| 4 | ON: start a new batch | `SAFEIDLE leave`, batch completes normally | not run |
| 5 | ON with `SAFE_IDLE_INACTIVE_MS=30000`: leave the gateway idle 30 s | heartbeat `state: SafeIdle`, `safe_idle: inactive` | not run |
| 6 | Deep sleep ON with short times: switch the hotspot off | `deep sleep #1` in the log, reboot after `DEEP_SLEEP_S`, sleeps again after the awake window | not run |
| 7 | Deep sleep ON: run a benchmark with the production link closed | B never sleeps during the benchmark | not run |

## 5. Known limits (by design, not measured)

- Windows mobile hotspot can switch itself off when no device is connected ("power saving" setting). With deep sleep on, turn that off or the hotspot may be gone when B wakes.
- While B sleeps, the operator page shows B disconnected. Start a batch only when B is back.
- `RTC_DATA_ATTR` sleep counter survives deep sleep only, not a power cut.
