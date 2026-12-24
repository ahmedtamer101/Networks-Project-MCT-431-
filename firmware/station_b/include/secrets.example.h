// Template. The real file is include/secrets.h (git-ignored, never committed).
// Copy this file to secrets.h and type your hotspot name and password.
#pragma once
#define WIFI_SSID "YOUR_HOTSPOT_NAME"
#define WIFI_PASS "YOUR_HOTSPOT_PASSWORD"

// MQTT login of station B (benchmark responder). Do not type these by hand:
//   python mosquitto/make_users.py --add station_b
// creates the user and appends these three lines to your secrets.h.
// Without MQTT_USER the firmware still builds; only the MQTT responder is off.
// #define MQTT_HOST "192.168.137.1"
// #define MQTT_USER "station_b"
// #define MQTT_PASS "<made by make_users.py>"

// UNTESTED optional encryption of the production link (branch bonus-untested, off by default).
// Do not type it by hand:  python gateway/make_prod_key.py  appends this line to your secrets.h.
// Used only when B is built with -DPROD_ENCRYPT=1 (see include/bonus_config.h).
// #define PROD_KEY_HEX "<32 hex characters, made by make_prod_key.py>"

// Wireless update (OTA) password, bonus feature (docs/ota.md). Do not type it by hand:
//   cd firmware/station_b ; python make_ota_pass.py
// appends a random 24-character OTA_PASS here. Without OTA_PASS, OTA is simply off.
// #define OTA_PASS "<made by make_ota_pass.py>"