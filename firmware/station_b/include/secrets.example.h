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
