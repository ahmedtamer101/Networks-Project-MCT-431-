// Password-protected wireless firmware update (OTA) of station B. Bonus feature, see docs/ota.md.
// It is ON only when include/secrets.h defines OTA_PASS (make it with: python make_ota_pass.py).
// Without OTA_PASS the firmware builds exactly as before and OTA is off.
//
// How it stays out of the way of production and the benchmark:
//   - It runs in its OWN FreeRTOS task on core 0, priority 1. loop() (production) and the
//     benchmark task are on core 1, so the password check (PBKDF2, slow) never delays them.
//   - It never starts an update while B is inspecting a part (prodBusy).
//   - When an update starts, loop() closes the production link and refuses new ones (otaActive),
//     so the gateway sees B disconnect and goes to its safe state (Fault). B never inspects
//     while its flash is being rewritten.
//   - A wrong password is logged and the OTA task then ignores invitations for 5 s.
#pragma once

void otaStart();  // call once after Wi-Fi and mDNS are up

extern volatile bool otaActive;  // true while an update is being received
