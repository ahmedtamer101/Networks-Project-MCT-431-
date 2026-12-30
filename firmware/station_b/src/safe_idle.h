// Safe idle (tested: docs/bonus_untested/safe_idle.md section 4) + optional deep sleep (UNTESTED) for station B.
// Compiled only when SAFE_IDLE_ENABLE=1 (include/bonus_config.h). Doc: docs/bonus_untested/safe_idle.md
//
// This module only DECIDES. main.cpp does the safe actions when tick() says "enter now":
//   stop the job being inspected (no verdict for it), forget N and K, reject new jobs.
// Safe idle ends ONLY when a NEW set_rule (new cmd_id) is applied. A repeated old set_rule does not end it.
#pragma once
#include <stdint.h>

namespace safeidle {

enum Cause : uint8_t { NONE = 0, LINK_LOST = 1, INACTIVE = 2 };

void begin();                   // first thing in setup(): logs why B woke up (power-on or sleep timer)
void noteActivity();            // a job or command arrived from the gateway
Cause tick(bool linkUp, bool busy);  // every loop(). Returns the cause ONCE, at the moment B must enter
bool active();                  // true while in safe idle
Cause cause();
const char* causeName(Cause c); // "link_lost" / "inactive" / "none"
void leave(const char* why);    // called by main.cpp when a new set_rule was applied

// Deep sleep (does nothing unless SAFE_IDLE_DEEP_SLEEP=1). lastBenchMs = millis() of the last
// benchmark traffic. Call from loop() AND while waiting for Wi-Fi. Never returns if B goes to sleep.
void sleepCheck(bool linkUp, uint32_t lastBenchMs);

}  // namespace safeidle
