// Benchmark responders of station B. See bench.h for the overview.
// Every responder does the same thing (s7::atr_respond): a good ATR comes back unchanged (echo),
// a bad one (length, CRC or payload wrong) gets a 9-byte NAK. Nothing is printed per message:
// printing would slow the answers down. A short count line is printed every 5 s when it changed.
#include "bench.h"

#include <Arduino.h>
#include <MQTT.h>
#include <ModbusIP_ESP8266.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <atr.h>
#include <crc16.h>
#include <lenframe.h>

#include "secrets.h"

#ifndef MQTT_HOST
#define MQTT_HOST "192.168.137.1"  // the Windows hotspot address of the gateway PC
#endif
#ifndef MQTT_PORT
#define MQTT_PORT 1883
#endif

#if SAFE_IDLE_ENABLE
volatile uint32_t benchLastMs = 0;  // UNTESTED: see bench.h
#endif

namespace {

const uint16_t PORT_TCP = 5001;
const uint16_t PORT_UDP = 5002;
const uint16_t PORT_MODBUS = 502;
const uint32_t MQTT_RETRY_MS = 3000;

struct Counters {
  uint32_t tcp, udp, mqtt, modbus, nak, mbDupIgnored, mbRejected, mqttQueueFull;
};
Counters cnt = {};

size_t respond(const uint8_t* in, size_t n, uint8_t* out, size_t cap) {
  size_t m = s7::atr_respond(in, n, out, cap);
  if (m == s7::ATR_NAK_LEN) cnt.nak++;  // a good record is at least 26 bytes, so 9 bytes = NAK
  return m;
}

// ---------------- TCP 5001: 2-byte length prefix + ATR ----------------
WiFiServer tcpServer(PORT_TCP);
WiFiClient tcpClient;
uint8_t tcpRx[512];
s7::LenFrameDecoder tcpDec(tcpRx, sizeof(tcpRx));

bool tcpTick() {
  WiFiClient nc = tcpServer.accept();
  if (nc) {  // a new connection from the gateway replaces the old one
    if (tcpClient) tcpClient.stop();
    tcpClient = nc;
    tcpClient.setNoDelay(true);  // TCP_NODELAY on
    tcpDec = s7::LenFrameDecoder(tcpRx, sizeof(tcpRx));
    logf("BENCH tcp: gateway connected from %s", tcpClient.remoteIP().toString().c_str());
  }
  if (!tcpClient) return false;
  int avail = tcpClient.available();
  if (avail <= 0) return false;
  uint8_t chunk[256];
  int n = tcpClient.read(chunk, avail < (int)sizeof(chunk) ? avail : (int)sizeof(chunk));
  for (int i = 0; i < n; i++) {
    int r = tcpDec.feed(chunk[i]);
    if (r > 0) {
      uint8_t resp[s7::ATR_MAX_FRAME];
      size_t m = respond(tcpDec.data(), (size_t)r, resp, sizeof(resp));
      uint8_t out[2 + s7::ATR_MAX_FRAME];
      size_t k = s7::lenframe_encode(resp, m, out, sizeof(out));
      tcpClient.write(out, k);
      cnt.tcp++;
    } else if (r < 0) {  // impossible length: the stream is out of sync, close it (gateway reconnects)
      logf("BENCH tcp: bad frame length, closing the connection");
      tcpClient.stop();
      break;
    }
  }
  return true;
}

// ---------------- UDP 5002: one ATR per datagram ----------------
WiFiUDP udp;

bool udpTick() {
  bool did = false;
  for (int guard = 0; guard < 8; guard++) {
    if (udp.parsePacket() <= 0) break;
    uint8_t in[256];  // a longer datagram is cut here and then fails the length check: NAK
    int len = udp.read(in, sizeof(in));
    if (len < 0) len = 0;
    uint8_t resp[s7::ATR_MAX_FRAME];
    size_t m = respond(in, (size_t)len, resp, sizeof(resp));
    udp.beginPacket(udp.remoteIP(), udp.remotePort());
    udp.write(resp, m);
    udp.endPacket();
    cnt.udp++;
    did = true;
  }
  return did;
}

// ---------------- MQTT: request on s7/bench/b/req/qN, answer on s7/bench/b/resp/qN at QoS N ----------------
#ifdef MQTT_USER
WiFiClient mqttNet;
MQTTClient mqtt(512);
struct Pending {
  uint8_t data[160];  // a longer payload is cut here and then fails the length check: NAK
  uint16_t len;
  uint8_t qos;
};
Pending pend[4];
int pHead = 0, pTail = 0;
uint32_t mqttLastTry = 0;
bool mqttUp = false, mqttFailLogged = false;

// Called from inside mqtt.loop(). The library must not be used from here, so the request is
// only copied; the answer is published right after loop() returns (same task, a few us later).
void onMqtt(MQTTClient* c, char topic[], char bytes[], int length) {
  int next = (pHead + 1) % 4;
  if (next == pTail) { cnt.mqttQueueFull++; return; }
  Pending& p = pend[pHead];
  size_t n = (size_t)length < sizeof(p.data) ? (size_t)length : sizeof(p.data);
  memcpy(p.data, bytes, n);
  p.len = (uint16_t)n;
  size_t tl = strlen(topic);
  p.qos = (tl > 0 && topic[tl - 1] == '1') ? 1 : 0;
  pHead = next;
}

bool mqttTick() {
  if (!mqtt.connected()) {
    if (mqttUp) {
      logf("BENCH mqtt: disconnected (lastError %d, returnCode %d)", (int)mqtt.lastError(), (int)mqtt.returnCode());
      mqttUp = false;
    }
    if (WiFi.status() != WL_CONNECTED || millis() - mqttLastTry < MQTT_RETRY_MS) return false;
    mqttLastTry = millis();
    mqtt.setWill("s7/b/online", "offline", true, 1);
    if (!mqtt.connect("station_b", MQTT_USER, MQTT_PASS)) {
      if (!mqttFailLogged) {  // say it once, then retry quietly every 3 s
        logf("BENCH mqtt: cannot connect to %s:%d (lastError %d, returnCode %d). Is the broker running? Retrying.",
             MQTT_HOST, MQTT_PORT, (int)mqtt.lastError(), (int)mqtt.returnCode());
        mqttFailLogged = true;
      }
      return false;
    }
    mqttNet.setNoDelay(true);  // TCP_NODELAY on
    mqtt.subscribe("s7/bench/b/req/q0", 0);
    mqtt.subscribe("s7/bench/b/req/q1", 1);
    mqtt.publish("s7/b/online", "online", true, 1);
    mqttUp = true;
    mqttFailLogged = false;
    logf("BENCH mqtt: connected to %s:%d as station_b", MQTT_HOST, MQTT_PORT);
    return true;
  }
  mqtt.loop();
  bool did = false;
  while (pTail != pHead) {
    Pending& p = pend[pTail];
    uint8_t resp[s7::ATR_MAX_FRAME];
    size_t m = respond(p.data, p.len, resp, sizeof(resp));
    // QoS 1: this call waits for the broker's PUBACK (arduino-mqtt behaviour)
    mqtt.publish(p.qos ? "s7/bench/b/resp/q1" : "s7/bench/b/resp/q0", (const char*)resp, (int)m, false, p.qos);
    pTail = (pTail + 1) % 4;
    cnt.mqtt++;
    did = true;
  }
  return did;
}

void mqttSetup() {
  mqtt.begin(MQTT_HOST, MQTT_PORT, mqttNet);
  mqtt.setKeepAlive(10);
  mqtt.setCleanSession(true);
  mqtt.setTimeout(1000);
  mqtt.onMessageAdvanced(onMqtt);
}
#else
bool mqttTick() { return false; }
void mqttSetup() { logf("BENCH mqtt: OFF (no MQTT_USER in include/secrets.h, see secrets.example.h)"); }
#endif

// ---------------- Modbus TCP 502: register block of docs/messages.md section 10 ----------------
// The library keeps its client sockets to itself; this subclass only switches TCP_NODELAY on.
class BenchModbus : public ModbusIP {
 public:
  void noDelay(bool recheck) {
    for (int i = 0; i < MODBUSIP_MAX_CLIENTS; i++) {
      WiFiClient* c = tcpclient[i];
      if (c && (c != seen_[i] || recheck) && c->connected() && !c->getNoDelay()) c->setNoDelay(true);
      seen_[i] = c;
    }
  }

 private:
  WiFiClient* seen_[MODBUSIP_MAX_CLIENTS] = {};
};

BenchModbus mb;
enum Hreg { H_SEQ = 0, H_TYPE = 1, H_JOB = 2, H_CRC = 8, H_BLEN = 16, H_BDATA = 17, H_COUNT = 86 };
enum Ireg {
  I_ACK_SEQ = 0, I_ACK_STATUS = 1, I_REASON = 2, I_DONE_SEQ = 3, I_DONE_ID = 4, I_DONE_PART = 6,
  I_VERDICT = 8, I_RES_CRC = 9, I_HB = 10, I_STATE = 11, I_UPTIME = 12, I_RULE = 14, I_BUSY = 15,
  I_RLEN = 16, I_RDATA = 17, I_COUNT = 86
};
enum Reason { R_BAD_CRC = 1, R_BAD_TYPE = 2, R_BAD_FIELD = 3 };

volatile bool mbWritten = false;  // set by the library when the gateway writes REQ_SEQ
uint16_t mbLastSeq = 0;
uint32_t mbLastJob = 0;

uint16_t onReqSeqWrite(TRegister* reg, uint16_t val) {
  mbWritten = true;
  return val;  // store the value as written
}

void mbStatusCrc() {  // RES_CRC = CRC-16 over input registers 0..8, big-endian bytes
  uint8_t b[18];
  for (int i = 0; i < 9; i++) {
    uint16_t v = mb.Ireg(i);
    b[2 * i] = (uint8_t)(v >> 8);
    b[2 * i + 1] = (uint8_t)v;
  }
  mb.Ireg(I_RES_CRC, s7::crc16_ccitt(b, sizeof(b)));
}

void mbReject(uint16_t seq, uint16_t reason) {  // acceptance = rejected; DONE_SEQ stays as it was
  mb.Ireg(I_ACK_SEQ, seq);
  mb.Ireg(I_ACK_STATUS, 2);
  mb.Ireg(I_REASON, reason);
  mbStatusCrc();
  cnt.mbRejected++;
}

bool modbusTick() {
  mb.task();  // serves whole Modbus requests; a FC16 block is complete when this returns
  static uint32_t lastRecheck = 0;
  bool recheck = millis() - lastRecheck >= 500;
  if (recheck) lastRecheck = millis();
  mb.noDelay(recheck);
  if (!mbWritten) return false;
  mbWritten = false;
  uint16_t seq = mb.Hreg(H_SEQ);
  if (seq == 0) return true;
  uint16_t r[9];
  for (int i = 1; i <= 8; i++) r[i] = mb.Hreg(i);
  uint32_t job = ((uint32_t)r[2] << 16) | r[3];
  if (seq == mbLastSeq) {
    if (job == mbLastJob) {  // the same request again: it is NOT executed again (Req. VIII)
      cnt.mbDupIgnored++;
      return true;
    }
    mbReject(seq, R_BAD_FIELD);  // same REQ_SEQ but another id: refuse
    return true;
  }
  mbLastSeq = seq;
  mbLastJob = job;
  uint8_t cb[14];
  for (int i = 1; i <= 7; i++) {
    cb[2 * (i - 1)] = (uint8_t)(r[i] >> 8);
    cb[2 * (i - 1) + 1] = (uint8_t)r[i];
  }
  if (s7::crc16_ccitt(cb, sizeof(cb)) != r[8]) { mbReject(seq, R_BAD_CRC); return true; }
  // Only REQ_TYPE 4 (BENCH) is served over Modbus for now; production jobs use the TCP link.
  if (r[1] != 4) { mbReject(seq, R_BAD_TYPE); return true; }
  uint16_t len = mb.Hreg(H_BLEN);
  if (len != 26 && len != 74 && len != 138) { mbReject(seq, R_BAD_FIELD); return true; }
  uint8_t in[s7::ATR_MAX_FRAME];
  for (int i = 0; i < len / 2; i++) {
    uint16_t v = mb.Hreg(H_BDATA + i);
    in[2 * i] = (uint8_t)(v >> 8);
    in[2 * i + 1] = (uint8_t)v;
  }
  uint8_t resp[s7::ATR_MAX_FRAME];
  size_t m = respond(in, len, resp, sizeof(resp));
  for (size_t i = 0; i < (m + 1) / 2; i++) {  // a 9-byte NAK: the last low byte is 0
    uint8_t lo = (2 * i + 1 < m) ? resp[2 * i + 1] : 0;
    mb.Ireg(I_RDATA + i, (uint16_t)((resp[2 * i] << 8) | lo));
  }
  mb.Ireg(I_RLEN, (uint16_t)m);
  mb.Ireg(I_ACK_SEQ, seq);  // acceptance
  mb.Ireg(I_ACK_STATUS, 1);
  mb.Ireg(I_REASON, 0);
  mb.Ireg(I_DONE_ID, (uint16_t)(job >> 16));
  mb.Ireg(I_DONE_ID + 1, (uint16_t)job);
  mb.Ireg(I_DONE_PART, 0);
  mb.Ireg(I_DONE_PART + 1, 0);
  mb.Ireg(I_VERDICT, 0);
  mb.Ireg(I_DONE_SEQ, seq);  // completion: written last
  mbStatusCrc();
  cnt.modbus++;
  return true;
}

void modbusSetup() {
  mb.server(PORT_MODBUS);
  mb.addHreg(0, 0, H_COUNT);
  mb.addIreg(0, 0, I_COUNT);
  mb.onSetHreg(H_SEQ, onReqSeqWrite);
}

// Heartbeat and status registers, once per second (section 10.2)
void statusRegsTick() {
  static uint32_t last = 0;
  if (millis() - last < 1000) return;
  last = millis();
  mb.Ireg(I_HB, (uint16_t)(mb.Ireg(I_HB) + 1));
  uint32_t up = millis() / 1000;
  mb.Ireg(I_UPTIME, (uint16_t)(up >> 16));
  mb.Ireg(I_UPTIME + 1, (uint16_t)up);
  mb.Ireg(I_STATE, prodBusy ? 1 : 0);
  mb.Ireg(I_RULE, prodRuleSet ? 1 : 0);
  mb.Ireg(I_BUSY, prodBusy ? 1 : 0);
}

void countsTick() {
  static Counters last = {};
  static uint32_t t = 0;
  if (millis() - t < 5000) return;
  t = millis();
  if (memcmp(&last, &cnt, sizeof(cnt)) == 0) return;
  last = cnt;
  logf("BENCH counts tcp=%lu udp=%lu mqtt=%lu modbus=%lu nak=%lu modbus_dup_ignored=%lu modbus_rejected=%lu mqtt_queue_full=%lu",
       (unsigned long)cnt.tcp, (unsigned long)cnt.udp, (unsigned long)cnt.mqtt, (unsigned long)cnt.modbus,
       (unsigned long)cnt.nak, (unsigned long)cnt.mbDupIgnored, (unsigned long)cnt.mbRejected,
       (unsigned long)cnt.mqttQueueFull);
}

void benchTask(void*) {
  tcpServer.begin();
  tcpServer.setNoDelay(true);
  udp.begin(PORT_UDP);
  modbusSetup();
  mqttSetup();
  logf("BENCH responders up: TCP %u, UDP %u, Modbus %u, MQTT broker %s:%d", PORT_TCP, PORT_UDP, PORT_MODBUS,
       MQTT_HOST, MQTT_PORT);
  for (;;) {
    bool did = tcpTick();
    did |= udpTick();
    did |= modbusTick();
    did |= mqttTick();
    statusRegsTick();
    countsTick();
#if SAFE_IDLE_ENABLE
    if (did) benchLastMs = millis();  // UNTESTED
#endif
    if (!did) vTaskDelay(1);  // nothing to do: sleep 1 ms (lets production and Wi-Fi run)
  }
}

}  // namespace

void benchStart() {
  // Same core and priority as loop() (production); each one sleeps 1 ms when idle.
  xTaskCreatePinnedToCore(benchTask, "bench", 12288, nullptr, 1, nullptr, 1);
}
