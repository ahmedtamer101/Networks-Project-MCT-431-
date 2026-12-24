// Template. The real file is secrets.h (git-ignored). Make it with:  python make_secrets.py
// then type the PHONE hotspot's name and password between the quotes. The hotspot must be 2.4 GHz.
#pragma once
#define WIFI_SSID "YOUR_PHONE_HOTSPOT_NAME"
#define WIFI_PASS "YOUR_PHONE_HOTSPOT_PASSWORD"
// Random topic, filled in by make_secrets.py, so that other users of the public broker do not see it.
#define TOPIC "s7proto2net/CHANGE_ME"
