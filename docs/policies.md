# Production mode: states, full-queue policy, safe state

This page explains how production mode behaves when things go right and when they go wrong.
Message formats are in `messages.md`; how to set up and run is in `production_link.md`.
All numbers in the "Measured" sections come from real runs on the two ESP32 boards (2026-12-24); the raw logs are named next to each number.

## 1. The four states (Req. VI)

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Running: start (target, cycle_ms, inspect_ms, N, K)
    Running --> Paused: pause
    Paused --> Running: resume
    Running --> Idle: batch complete (all parts produced AND inspected)
    Running --> Idle: stop
    Paused --> Idle: stop
    Running --> Fault: any problem in section 3
    Paused --> Fault: any problem in section 3
    Fault --> Idle: stop (the operator acknowledges the fault)
```

| State | What happens |
|---|---|
| **Idle** | Nothing is produced. A new batch can be started. |
| **Running** | A makes a part every `cycle_ms`. The gateway puts it in the queue and sends queued parts to B one at a time. B returns PASS or FAIL. |
| **Paused** | The whole line holds. A makes no new part. The gateway sends no new job to B. The job that is already at B finishes and is counted. The parts in the queue stay there. `resume` continues exactly where it stopped. |
| **Fault** | The safe state (section 3). Nothing new is produced or sent. Nothing more is counted. |

**Batch complete** means: every one of the `target` parts was produced **and** inspected, and B returned a verdict for each. The gateway then reports the final counts (`inspected`, `accepted` = PASS, `rejected` = FAIL) and goes back to Idle.

Small details:
- If A has already made all its parts and only B is still busy, pause and resume act on the gateway only (A is already Idle).
- `stop` always ends in Idle, even if A cannot be reached. A rebooted or unplugged A starts in Idle anyway. If A is still running but did not hear the stop, the gateway refuses its next part. A then goes to its own Fault and stops making parts.

## 2. Full-queue policy: block production (Req. IV)

The gateway's inspection queue holds **16 parts** (`queue_capacity` in `gateway/s7gw/config.py`, `--queue-cap` on the command line).

When the queue is full:
1. A sends a new part. The gateway answers `rejected`, reason `queue_full`.
2. A **keeps that same part** (same `job_id`, same `part_id`), waits 200 ms, and asks again.
3. Meanwhile, A makes no further parts. Production is blocked, not lost.
4. As soon as B finishes a job, a slot is free, and the next request from A is accepted.

Why this policy: no part is ever thrown away or counted twice. A part counts as "produced" only when the gateway has accepted it into the queue. Blocking is how a real line behaves when the next machine is slow: the conveyor backs up.

When it is **not** blocking but a Fault: if B stops answering, the queue stays full. But B's missing heartbeat or its missing result already causes a Fault (section 3), so the line never waits forever.

Measured: run2 in `production_link.md` (queue capacity 2, production 20x faster than inspection). Production was blocked 38 times and no part was lost.

## 3. Safe state: Fault (Req. IX)

### What causes a Fault

| Problem | How it is noticed | Typical time to notice |
|---|---|---|
| A's USB cable unplugged | Windows reports the COM port lost | immediately (polled every 0.25 s) |
| B powered off or out of range | no heartbeat from B for 3 s | up to 3 s after the last heartbeat |
| Wi-Fi network switched off | Windows closes the TCP connection to B (or: no heartbeat for 3 s) | immediately, at most 3 s |
| a device rebooted | its heartbeat uptime goes backwards | at its first heartbeat |
| a command or job is not acknowledged | 4 sends (1 s apart), same id, no `ack` | 4 s |
| a job is acknowledged but not finished | no `result` within `inspect_ms + 5 s` | `inspect_ms` + 5 s |
| a result uses the wrong N, K or part_id | checked on every result | immediately |
| A reports Fault itself | A's heartbeat says `Fault` | at its next heartbeat |

### What the gateway does in Fault

1. It stops: no new jobs go to B, and the gateway tells A to stop (if A can be reached).
2. It logs a `fault` event with the reason and the list of **unfinished** job ids: the job that was at B plus the jobs in the queue.
3. Unfinished jobs are **never counted** as accepted or rejected. A result for them that arrives later is logged as "not counted" and dropped.
4. It stays in Fault until the operator sends `stop`. There is no automatic restart, because a person should see the problem first. After `stop` the gateway is Idle, and a new batch can be started once both devices send heartbeats again.

### Stale and duplicate data (Req. VIII, IX)
- **Stale result:** the gateway accepts a `result` only if its `job_id` is the job it is waiting for right now, and only within the maximum age (10 s, or the completion deadline if longer). Anything else is logged (`stale_or_duplicate_result`) and ignored. It can never become new data.
- **Old batch:** every start and stop gives the batch a new number. A result for a job from an older batch is dropped (`old_batch_result_dropped`), even if it arrives just after a stop.
- **Duplicates:** A and B remember the last 32 ids they accepted. The same id again is answered with `"dup":true` and is **not executed again**. B repeats its stored result instead of inspecting again. The gateway also never queues the same part twice, and never reuses an id (its id counters are saved to disk).
- **Stale device:** a device with no heartbeat for 3 s counts as disconnected. Its last status is never shown as if it were current (`hb_age_ms` in the status).

## 4. Measured on the real boards (2026-12-24)

Settings: cycle 500 ms, inspect 300 ms, N=7, K=3, heartbeat every 1 s, disconnected after 3 s, serial reopen every 0.25 s, TCP reconnect every 0.5 s.
Raw data: `results/production_recovery.csv` (one row per test) and the logs named below. All times are on the gateway PC's monotonic clock.

| Test | Interruption -> Fault | Device back -> first good heartbeat | Device back -> first PASS/FAIL of new batch | Unfinished jobs (not counted) |
|---|---|---|---|---|
| Unplug A's USB, ~27 s | **0.19 s** | **0.43 s** | **1.13 s** | none (no job was waiting at that moment) |
| Unplug B's USB (power off), ~29 s | **2.44 s** (3.23 s after B's last heartbeat) | **4.83 s** | **5.51 s** | 6 (job 2212 at B, 2213-2217 queued) |
| Hotspot off, ~17 s, then on | **about 0 s** (see note 1) | **8.30 s** after the hotspot was stable (12.0 s after it first came up, see note 2) | **9.03 s** after stable | 1 (job 4128) |

"Device back" means: A's COM port reappears; B's COM port reappears (power back); the hotspot address 192.168.137.1 is back. The time the cable was out or the hotspot was off is controlled by the person doing the test, so it is reported separately in the CSV (`outage_s_person`) and is not part of the recovery time.

What the B unplug time is made of (from B's own debug log, same clock): power back at 101.07 s -> B boots (+0.85 s) -> joins Wi-Fi (+2.47 s) -> gateway's TCP connects (+3.82 s) -> first heartbeat (+4.83 s). The last second is there because B sends its first heartbeat 1 s after a connection opens.

Notes, stated honestly:
1. In the Wi-Fi test the CSV shows `detect_s = -0.052`. That is a measurement artifact, not a real negative time. Windows closed the TCP connection 52 ms before the hotspot watcher (which polls every 50 ms) noticed that the address was gone. The Fault came 0.42 s after B's last heartbeat.
2. When the hotspot was switched on, its address came up at 44.53 s, went away at 44.73 s, and came back for good at 48.21 s. The CSV measures from the first "up" (12.0 s). The table also gives the time from the stable "up" (8.3 s). Of those 8.3 s, 7.3 s passed before the TCP connection opened. B does not log Wi-Fi events, so we cannot say how much of that was B rejoining Wi-Fi and how much was the gateway's reconnect attempts.
3. In the Wi-Fi test, job 4128 was "delivered" on the gateway side: the bytes were handed to the PC's TCP socket. But B's own log shows it never arrived. This is why delivery is never counted as completion.
4. Each test was run once. The numbers are single measurements, not averages.

Other hardware tests (all passed):
- **Pause/resume**: `results/logs/20261224_010340_prod_pause*` and `20261224_011111_prod_pause*`. While paused for 5 s, A made no new part, B got no new job, and the queue stayed the same (6, then 7). After resume the batch completed 20/20, and `verify_run.py` = OK.
- **Duplicate and stale jobs sent to B**: `results/logs/20261224_010407_b_dup_stale*`, `20261224_010423_b_dup_stale*`, `20261224_011135_b_dup_stale*`, 9/9 checks each. A finished job sent again gets a dup ack and the same result in ~0.02 s, with no new inspection. A job sent 3 times during inspection gets 1 accept, 2 dup acks, 1 result and 1 inspection. An old `set_rule` id replayed with different N/K is answered dup, and the rule does not change. A result arriving 2.0 s after the gateway gave up is logged as stale and ignored. B's own debug log shows every job inspected exactly once.

Code version: the unplug and Wi-Fi tests (01:04-01:10) ran before one last gateway change, which only stops a harmless Python warning ("Future exception was never retrieved") after a link loss. The pause and duplicate/stale tests were repeated at 01:11 on the final code, and both passed again. Station firmware is unchanged since commit `e7739ce`.
