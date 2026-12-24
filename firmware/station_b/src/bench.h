// Benchmark responders of station B (docs/messages.md 2, 9, 10, 11).
// They run in their OWN FreeRTOS task, separate from production (loop()), so a slow MQTT
// reconnect or a burst of benchmark traffic can never delay a production heartbeat or job.
//   TCP  port 5001  length-framed ATR, echo or NAK
//   UDP  port 5002  one ATR per datagram, echo or NAK
//   MQTT            s7/bench/b/req/q0 and /q1 -> s7/bench/b/resp/q0 and /q1 (same QoS as the request)
//   Modbus TCP 502  register block of section 10, REQ_TYPE 4 (BENCH)
// They only echo. They never decide a verdict and never touch production state.
#pragma once
#include <stdint.h>

void benchStart();  // call once after Wi-Fi is up

// Shared with main.cpp
void logf(const char* fmt, ...);
extern volatile bool prodRuleSet;  // for the Modbus status registers RULE_SET and BUSY
extern volatile bool prodBusy;

#include "bonus_config.h"
#if SAFE_IDLE_ENABLE
// UNTESTED (branch bonus-untested): millis() of the last benchmark traffic, so deep sleep never
// cuts a benchmark run. Only exists when SAFE_IDLE_ENABLE=1.
extern volatile uint32_t benchLastMs;
#endif
