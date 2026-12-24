// Password-protected OTA of station B. See ota.h for the overview and docs/ota.md for the steps.
#include "ota.h"

#include <Arduino.h>
#include <esp_ota_ops.h>

#include "bench.h"  // logf(), prodBusy
#include "secrets.h"

volatile bool otaActive = false;

// Which flash slot B runs from: a USB flash runs from app0, each wireless update switches slot.
static const char* runningSlot() {
  const esp_partition_t* p = esp_ota_get_running_partition();
  return p ? p->label : "?";
}

#ifdef OTA_PASS
#include <ArduinoOTA.h>
#include <ESPmDNS.h>

// A short password would be easy to guess by anyone on the hotspot.
static_assert(sizeof(OTA_PASS) - 1 >= 12, "OTA_PASS in include/secrets.h is too short: run make_ota_pass.py");

namespace {

const uint16_t OTA_PORT = 3232;                // UDP, the standard ArduinoOTA port
const uint32_t OTA_POLL_MS = 20;               // how often the OTA task looks for an invitation
const uint32_t AUTH_FAIL_PAUSE_MS = 5000;      // after a wrong password, ignore invitations this long
volatile bool authFailed = false;

const char* errName(ota_error_t e) {
  switch (e) {
    case OTA_AUTH_ERROR: return "wrong password";
    case OTA_BEGIN_ERROR: return "begin (image too big?)";
    case OTA_CONNECT_ERROR: return "connect back to the PC failed (firewall?)";
    case OTA_RECEIVE_ERROR: return "receive";
    case OTA_END_ERROR: return "end (image check failed)";
  }
  return "unknown";
}

void otaTask(void*) {
  for (;;) {
    // Never start (or authenticate) an update while a part is being inspected.
    // A waiting invitation stays in the UDP buffer; espota retries anyway.
    if (!prodBusy) ArduinoOTA.handle();
    if (authFailed) {
      authFailed = false;
      vTaskDelay(pdMS_TO_TICKS(AUTH_FAIL_PAUSE_MS));
    }
    vTaskDelay(pdMS_TO_TICKS(OTA_POLL_MS));
  }
}

}  // namespace

void otaStart() {
  ArduinoOTA.setHostname("station-b");
  ArduinoOTA.setPort(OTA_PORT);
  ArduinoOTA.setPassword(OTA_PASS);   // never printed
  ArduinoOTA.setMdnsEnabled(false);   // main.cpp already runs mDNS as station-b.local
  ArduinoOTA.onStart([]() {
    otaActive = true;                 // loop() closes the production link
    logf("OTA: update started, production stopped");
  });
  ArduinoOTA.onEnd([]() { logf("OTA: update received and checked, rebooting"); });
  ArduinoOTA.onError([](ota_error_t e) {
    if (e == OTA_AUTH_ERROR) {
      authFailed = true;
      logf("OTA: REJECTED, wrong password. Ignoring OTA for %lu s", (unsigned long)(AUTH_FAIL_PAUSE_MS / 1000));
    } else {
      logf("OTA: failed (%s). Old firmware keeps running", errName(e));
    }
    otaActive = false;                // production may accept the gateway again
  });
  ArduinoOTA.begin();
  MDNS.enableArduino(OTA_PORT, true); // advertise the OTA service (auth = yes)
  xTaskCreatePinnedToCore(otaTask, "ota", 8192, nullptr, 1, nullptr, 0);
  logf("OTA: on, UDP port %u, password required, running from %s", OTA_PORT, runningSlot());
}

#else

void otaStart() {
  logf("OTA: OFF (no OTA_PASS in include/secrets.h, see secrets.example.h), running from %s", runningSlot());
}

#endif
