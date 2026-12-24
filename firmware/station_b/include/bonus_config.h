// Bonus features of station B. Safe idle / deep sleep: UNTESTED, never built or run with them on.
// Encryption: what was tested is in docs/bonus_untested/encryption.md section 4.
// Everything here is OFF by default: with this file unchanged, station B behaves exactly as on master.
// Docs: docs/bonus_untested/safe_idle.md and docs/bonus_untested/encryption.md
//
// Turn a feature on WITHOUT editing this file: add lines under build_flags in platformio.ini, e.g.
//   build_flags =
//     !python ../git_rev.py
//     -DSAFE_IDLE_ENABLE=1
//     -DSAFE_IDLE_DEEP_SLEEP=1
//     -DPROD_ENCRYPT=1
#pragma once

// ---------- (1) Safe idle on network drop or long inactivity ----------
#ifndef SAFE_IDLE_ENABLE
#define SAFE_IDLE_ENABLE 0          // 1 = on
#endif
#ifndef SAFE_IDLE_LINK_GRACE_MS
#define SAFE_IDLE_LINK_GRACE_MS 3000UL    // gateway link gone this long -> safe idle (same as gateway hb_timeout_s)
#endif
#ifndef SAFE_IDLE_INACTIVE_MS
#define SAFE_IDLE_INACTIVE_MS 600000UL    // no job/command for 10 min (and not busy) -> safe idle
#endif

// Optional deep sleep with timer wake. Needs SAFE_IDLE_ENABLE=1.
// B sleeps only when: in safe idle, NO gateway connection and NO benchmark traffic for the time below.
#ifndef SAFE_IDLE_DEEP_SLEEP
#define SAFE_IDLE_DEEP_SLEEP 0      // 1 = on
#endif
#ifndef DEEP_SLEEP_AFTER_MS
#define DEEP_SLEEP_AFTER_MS 300000UL      // after a normal power-on/reset: 5 min alone before sleeping
#endif
#ifndef DEEP_SLEEP_AWAKE_WINDOW_MS
#define DEEP_SLEEP_AWAKE_WINDOW_MS 60000UL // after a timer wake: 60 s to find Wi-Fi + gateway, else sleep again
#endif
#ifndef DEEP_SLEEP_S
#define DEEP_SLEEP_S 60UL                  // sleep length; the timer wakes B (a wake is a full reboot)
#endif

#if SAFE_IDLE_DEEP_SLEEP && !SAFE_IDLE_ENABLE
#error "SAFE_IDLE_DEEP_SLEEP=1 needs SAFE_IDLE_ENABLE=1"
#endif

// ---------- (2) Optional encryption of the production link (TCP 5000) ----------
// AES-128-GCM with a pre-shared key. Needs PROD_KEY_HEX (32 hex characters) in include/secrets.h,
// made by:  python gateway/make_prod_key.py   (the gateway must be started with --encrypt-b).
// The benchmark ports (5001, 5002, MQTT, Modbus) are NOT encrypted.
#ifndef PROD_ENCRYPT
#define PROD_ENCRYPT 0              // 1 = on
#endif
