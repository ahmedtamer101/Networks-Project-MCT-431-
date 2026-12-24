// UNTESTED. Safe idle + optional deep sleep for station B (branch bonus-untested). Never built or run.
// See safe_idle.h and docs/bonus_untested/safe_idle.md
#include "bonus_config.h"
#if SAFE_IDLE_ENABLE
#include "safe_idle.h"
#include <Arduino.h>
#include <WiFi.h>
#include <esp_sleep.h>
#include "bench.h"  // logf

namespace safeidle {

// RTC memory survives deep sleep (not a power cut). Only used for the log line.
RTC_DATA_ATTR static uint32_t sleepCount = 0;

static bool wokeByTimer = false;
static Cause cur = NONE;
static bool linkWasUp = false;
static uint32_t linkDownAt = 0;    // millis() when the gateway link was last lost (0 = boot)
static uint32_t lastActivity = 0;  // millis() of the last job/command

void begin() {
  esp_sleep_wakeup_cause_t c = esp_sleep_get_wakeup_cause();
  wokeByTimer = (c == ESP_SLEEP_WAKEUP_TIMER);
  if (wokeByTimer)
    logf("SAFEIDLE woke from deep sleep by timer (sleep #%lu). RAM was lost: no rule, no id tables.",
         (unsigned long)sleepCount);
  else
    logf("SAFEIDLE enabled (UNTESTED). link grace %lu ms, inactivity %lu ms, deep sleep %s",
         (unsigned long)SAFE_IDLE_LINK_GRACE_MS, (unsigned long)SAFE_IDLE_INACTIVE_MS,
         SAFE_IDLE_DEEP_SLEEP ? "ON" : "off");
  lastActivity = millis();
}

void noteActivity() { lastActivity = millis(); }
bool active() { return cur != NONE; }
Cause cause() { return cur; }

const char* causeName(Cause c) {
  switch (c) {
    case LINK_LOST: return "link_lost";
    case INACTIVE: return "inactive";
    default: return "none";
  }
}

static Cause enter(Cause c) {
  cur = c;
  logf("SAFEIDLE enter (%s): job stopped, rule forgotten, new jobs rejected until a NEW set_rule",
       causeName(c));
  return c;
}

void leave(const char* why) {
  if (cur == NONE) return;
  logf("SAFEIDLE leave (%s was %s)", why, causeName(cur));
  cur = NONE;
  lastActivity = millis();
}

Cause tick(bool linkUp, bool busy) {
  uint32_t now = millis();
  if (linkUp && !linkWasUp) linkWasUp = true;
  if (!linkUp && linkWasUp) {
    linkWasUp = false;
    linkDownAt = now;
  }
  if (cur != NONE) return NONE;  // already in safe idle
  if (!linkUp && now - linkDownAt >= SAFE_IDLE_LINK_GRACE_MS) return enter(LINK_LOST);
  if (linkUp && !busy && now - lastActivity >= SAFE_IDLE_INACTIVE_MS) return enter(INACTIVE);
  return NONE;
}

void sleepCheck(bool linkUp, uint32_t lastBenchMs) {
#if SAFE_IDLE_DEEP_SLEEP
  if (linkUp) return;
  if (cur == NONE && WiFi.status() == WL_CONNECTED) return;  // with Wi-Fi up, sleep only from safe idle
  uint32_t now = millis();
  uint32_t alone = wokeByTimer ? DEEP_SLEEP_AWAKE_WINDOW_MS : DEEP_SLEEP_AFTER_MS;
  uint32_t since = linkDownAt;  // 0 if the gateway never connected since boot/wake
  if (now - since < alone) return;
  if (lastBenchMs != 0 && now - lastBenchMs < alone) return;  // benchmark traffic recently: stay awake
  sleepCount++;
  logf("SAFEIDLE deep sleep #%lu for %lu s (no gateway for %lu ms). Wake = reboot.",
       (unsigned long)sleepCount, (unsigned long)DEEP_SLEEP_S, (unsigned long)(now - since));
  Serial.flush();
  WiFi.disconnect(true);
  esp_sleep_enable_timer_wakeup((uint64_t)DEEP_SLEEP_S * 1000000ULL);
  esp_deep_sleep_start();  // never returns
#else
  (void)linkUp;
  (void)lastBenchMs;
#endif
}

}  // namespace safeidle
#endif  // SAFE_IDLE_ENABLE
