#include <Arduino.h>

static const char* STATION_NAME = "station_b";

void setup() {
  Serial.begin(115200);
  delay(500);
}

void loop() {
  Serial.printf("Hello from %s (uptime %lu ms)\n", STATION_NAME, millis());
  delay(1000);
}
