// PROTOTYPE, not integrated with the production system.
// Joins a phone hotspot, connects to a public MQTT broker over TLS, and answers  "ping <seq>"
// on <TOPIC>/ping  with  "pong <seq>"  on <TOPIC>/reply. Test data only.
// Its IP address is printed on USB only; it is never sent through the broker.
#include <Arduino.h>
#include <MQTT.h>
#include <NetworkClientSecure.h>
#include <WiFi.h>
#include <esp_random.h>
#include "ca_cert.h"
#include "config.h"
#include "secrets.h"

static NetworkClientSecure net;
static MQTTClient mqtt(256);
static String pendingSeq;  // set by the callback, answered from loop() (no publish inside the callback)
static uint32_t lastInfo = 0, lastTry = 0;

static void onMessage(String& topic, String& payload) {
  if (payload.startsWith("ping ")) pendingSeq = payload.substring(5);
}

static void joinWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  Serial.println("Joining the phone hotspot (name from secrets.h, not printed) ...");
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    if (millis() - t0 > 15000) {
      Serial.printf("Wi-Fi not connected (status %d): check name/password and that the hotspot is 2.4 GHz\n", (int)WiFi.status());
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASS);
      t0 = millis();
    }
  }
  configTime(0, 0, "pool.ntp.org");  // the clock is used to check the certificate's dates
  for (int i = 0; i < 20 && time(nullptr) < 1700000000; i++) delay(250);
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("two-networks PROTOTYPE boot");
  joinWifi();
  net.setCACert(ROOT_CA);
  mqtt.begin(BROKER_HOST, BROKER_PORT, net);
  mqtt.onMessage(onMessage);
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) joinWifi();
  if (!mqtt.connected() && millis() - lastTry > 3000) {
    lastTry = millis();
    char id[32];
    snprintf(id, sizeof(id), "s7proto-%08lx", (unsigned long)esp_random());
    if (mqtt.connect(id) && mqtt.subscribe(TOPIC "/ping")) {
      Serial.println("MQTT connected over TLS (certificate verified)");
    } else {
      char err[100] = "";
      net.lastError(err, sizeof(err));
      Serial.printf("MQTT connect failed (mqtt %d, tls: %s)\n", (int)mqtt.lastError(), err);
    }
  }
  mqtt.loop();
  if (pendingSeq.length()) {
    mqtt.publish(TOPIC "/reply", "pong " + pendingSeq);
    pendingSeq = "";
  }
  if (millis() - lastInfo > 2000) {
    lastInfo = millis();
    Serial.printf("NET ip=%s mask=%s gw=%s rssi=%d mqtt=%d\n", WiFi.localIP().toString().c_str(),
                  WiFi.subnetMask().toString().c_str(), WiFi.gatewayIP().toString().c_str(), WiFi.RSSI(),
                  mqtt.connected() ? 1 : 0);
  }
  delay(1);
}
