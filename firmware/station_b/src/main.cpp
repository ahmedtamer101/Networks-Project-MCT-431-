// station_b - Inspection station (ESP32 B).
// UNTESTED changes on branch bonus-untested (never built or run): optional safe idle / deep sleep
// (SAFE_IDLE_ENABLE) and optional encryption of this link (PROD_ENCRYPT). Both OFF by default
// (include/bonus_config.h); with them off this file does what master does. Docs: docs/bonus_untested/
// Talks to the gateway over Wi-Fi, TCP port 5000, length-prefixed JSON (docs/messages.md 4, 5).
// B is the ONLY place where the verdict is computed (Req. III):
//     reject (FAIL) when (part_id + K) mod N == 0, else PASS.
// N and K are never stored in firmware; they arrive at run time in a `set_rule` command.
// The benchmark responders (TCP 5001, UDP 5002, MQTT, Modbus 502) are in bench.cpp, in their own task.
// Password-protected wireless update (OTA, only if secrets.h has OTA_PASS) is in ota.cpp, own task.
#include <Arduino.h>
#include <ArduinoJson.h>
#include <ESPmDNS.h>
#include <WiFi.h>
#include <idtable.h>
#include <lenframe.h>
#include "bench.h"
#include "ota.h"
#include "secrets.h"
#include "bonus_config.h"  // UNTESTED bonus switches, all OFF by default
#if SAFE_IDLE_ENABLE
#include "safe_idle.h"
#endif
#if PROD_ENCRYPT
#include "prodcrypt.h"
#ifndef PROD_KEY_HEX
#error "PROD_ENCRYPT=1 needs PROD_KEY_HEX in include/secrets.h (run: python gateway/make_prod_key.py)"
#endif
static const size_t FRAME_EXTRA = prodcrypt::OVERHEAD;
#else
static const size_t FRAME_EXTRA = 0;
#endif

#ifndef FW_COMMIT
#define FW_COMMIT "unknown"
#endif

static const char* DEV = "station_b";
static const uint16_t PORT_PROD = 5000;
static const uint32_t HB_PERIOD_MS = 1000;

WiFiServer server(PORT_PROD);
WiFiClient client;
static uint8_t rxBuf[512];
s7::LenFrameDecoder decoder(rxBuf, sizeof(rxBuf));

// ---- run-time settings (all come from the gateway) ----
static bool ruleSet = false;
static uint32_t ruleN = 1, ruleK = 0;
static uint32_t inspectMs = 300;  // default until the gateway sends set_inspect_ms

// ---- what we remember about ids already seen (duplicate prevention) ----
struct CmdRec { const char* result = "applied"; };
struct JobRec {
  bool finished = false;
  uint32_t partId = 0;
  bool fail = false;
  uint32_t N = 0, K = 0;
  bool aborted = false;  // UNTESTED (safe idle): stopped before its verdict; never inspected again
};
static s7::IdTable<CmdRec, 32> seenCmds;
static s7::IdTable<JobRec, 32> seenJobs;

// ---- the job being inspected right now ----
static bool busy = false;
static uint32_t curJob = 0, curPart = 0, curN = 1, curK = 0;
static uint32_t curStart = 0;

static uint32_t hbSeq = 0, lastHb = 0;

// Copies for the Modbus status registers (read by the benchmark task)
volatile bool prodRuleSet = false;
volatile bool prodBusy = false;

// Debug text on B's USB port. Two tasks print, so one line at a time (mutex).
static SemaphoreHandle_t logMutex = nullptr;
void logf(const char* fmt, ...) {
  char line[200];
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(line, sizeof(line), fmt, ap);
  va_end(ap);
  if (logMutex) xSemaphoreTake(logMutex, portMAX_DELAY);
  Serial.printf("[%lu] %s\n", (unsigned long)millis(), line);
  if (logMutex) xSemaphoreGive(logMutex);
}

// Serialize + frame + write. Returns true if the bytes were handed to the TCP socket.
static bool sendDoc(JsonDocument& doc) {
  if (!client || !client.connected()) return false;
  char json[256];
  size_t n = serializeJson(doc, json, sizeof(json));
#if PROD_ENCRYPT  // UNTESTED: nothing is sent before both hellos; then every frame is AES-GCM sealed
  if (!prodcrypt::ready()) return false;
  uint8_t sealed[256 + FRAME_EXTRA];
  size_t bodyLen = prodcrypt::seal((const uint8_t*)json, n, sealed, sizeof(sealed));
  if (bodyLen == 0) return false;
  const uint8_t* body = sealed;
#else
  const uint8_t* body = (const uint8_t*)json;
  size_t bodyLen = n;
#endif
  uint8_t out[2 + 256 + FRAME_EXTRA];
  size_t m = s7::lenframe_encode(body, bodyLen, out, sizeof(out));
  if (m == 0) return false;
  logf("TX %.*s", (int)n, json);
  return client.write(out, m) == m;
}

static void sendAck(const char* idKey, uint32_t id, bool hasId, bool accepted,
                    const char* reason, bool dup) {
  JsonDocument d;
  d["v"] = 1;
  d["type"] = "ack";
  if (hasId) d[idKey] = id;
  d["status"] = accepted ? "accepted" : "rejected";
  if (!accepted) d["reason"] = reason;
  if (dup) d["dup"] = true;
  sendDoc(d);
}

static void sendDone(uint32_t cmdId, const char* result) {
  JsonDocument d;
  d["v"] = 1;
  d["type"] = "done";
  d["cmd_id"] = cmdId;
  d["result"] = result;
  sendDoc(d);
}

static void sendResult(uint32_t jobId, const JobRec& r) {
  JsonDocument d;
  d["v"] = 1;
  d["type"] = "result";
  d["job_id"] = jobId;
  d["part_id"] = r.partId;
  d["verdict"] = r.fail ? "FAIL" : "PASS";
  d["N"] = r.N;
  d["K"] = r.K;
  sendDoc(d);
}

static void sendHb() {
  JsonDocument d;
  d["v"] = 1;
  d["type"] = "hb";
  d["dev"] = DEV;
  d["seq"] = hbSeq++;
  d["up_ms"] = (uint32_t)millis();
#if SAFE_IDLE_ENABLE  // UNTESTED: the gateway stores B's state but does not act on it
  d["state"] = safeidle::active() ? "SafeIdle" : (busy ? "Running" : "Idle");
  if (safeidle::active()) d["safe_idle"] = safeidle::causeName(safeidle::cause());
#else
  d["state"] = busy ? "Running" : "Idle";
#endif
  d["rule_set"] = ruleSet;
  d["busy"] = busy;
  d["fw"] = FW_COMMIT;       // firmware git commit, recorded with every benchmark run
  d["rssi"] = WiFi.RSSI();   // Wi-Fi signal (dBm), recorded with every benchmark run
  sendDoc(d);
}

// Read a required unsigned-integer field. false = missing or not an integer.
static bool getU32(JsonVariantConst v, uint32_t& out) {
  if (!v.is<uint32_t>()) return false;
  out = v.as<uint32_t>();
  return true;
}

static void handleSetRule(JsonDocument& doc) {
  uint32_t cmd, n, k;
  if (!getU32(doc["cmd_id"], cmd)) return sendAck("cmd_id", 0, false, false, "bad_field", false);
  if (!getU32(doc["N"], n) || !getU32(doc["K"], k)) return sendAck("cmd_id", cmd, true, false, "bad_field", false);
  CmdRec* seen = seenCmds.find(cmd);
#if SAFE_IDLE_ENABLE  // UNTESTED: an OLD set_rule cannot re-arm B, and B must not say "applied" for it
  if (seen && safeidle::active()) return sendAck("cmd_id", cmd, true, false, "safe_idle", true);
#endif
  if (seen) {  // same id again: do NOT execute again, repeat the answers
    sendAck("cmd_id", cmd, true, true, nullptr, true);
    sendDone(cmd, seen->result);
    return;
  }
  if (n < 1 || n > 65535 || k > 65535) return sendAck("cmd_id", cmd, true, false, "out_of_range", false);
  seenCmds.add(cmd);
  sendAck("cmd_id", cmd, true, true, nullptr, false);  // acceptance
  ruleN = n; ruleK = k; ruleSet = true;                // applied live
  logf("RULE applied N=%lu K=%lu", (unsigned long)n, (unsigned long)k);
#if SAFE_IDLE_ENABLE
  safeidle::leave("new set_rule applied");  // UNTESTED: the only way out of safe idle
#endif
  sendDone(cmd, "applied");                            // completion
}

static void handleSetInspect(JsonDocument& doc) {
  uint32_t cmd, ms;
  if (!getU32(doc["cmd_id"], cmd)) return sendAck("cmd_id", 0, false, false, "bad_field", false);
  if (!getU32(doc["ms"], ms)) return sendAck("cmd_id", cmd, true, false, "bad_field", false);
  CmdRec* seen = seenCmds.find(cmd);
  if (seen) {
    sendAck("cmd_id", cmd, true, true, nullptr, true);
    sendDone(cmd, seen->result);
    return;
  }
  if (ms > 60000) return sendAck("cmd_id", cmd, true, false, "out_of_range", false);
  seenCmds.add(cmd);
  sendAck("cmd_id", cmd, true, true, nullptr, false);
  inspectMs = ms;
  logf("INSPECT time set to %lu ms", (unsigned long)ms);
  sendDone(cmd, "applied");
}

static void handleJob(JsonDocument& doc) {
  uint32_t job, part;
  if (!getU32(doc["job_id"], job)) return sendAck("job_id", 0, false, false, "bad_field", false);
  if (!getU32(doc["part_id"], part)) return sendAck("job_id", job, true, false, "bad_field", false);
  JobRec* seen = seenJobs.find(job);
  if (seen) {  // duplicate: never inspect twice. Repeat ack, and the result if we already have it.
    if (seen->aborted) return sendAck("job_id", job, true, false, "aborted", true);  // UNTESTED (safe idle)
    sendAck("job_id", job, true, true, nullptr, true);
    if (seen->finished) sendResult(job, *seen);
    return;
  }
  if (part < 1) return sendAck("job_id", job, true, false, "out_of_range", false);
#if SAFE_IDLE_ENABLE
  if (safeidle::active()) return sendAck("job_id", job, true, false, "safe_idle", false);  // UNTESTED
#endif
  if (!ruleSet) return sendAck("job_id", job, true, false, "no_rule", false);
  if (busy) return sendAck("job_id", job, true, false, "busy", false);
  JobRec* rec = seenJobs.add(job);
  rec->partId = part;
  rec->N = ruleN;  // remember which rule this job will use
  rec->K = ruleK;
  busy = true;
  curJob = job; curPart = part; curN = ruleN; curK = ruleK;
  curStart = millis();
  sendAck("job_id", job, true, true, nullptr, false);  // acceptance
}

static void handleMessage(const uint8_t* data, size_t n) {
  logf("RX %.*s", (int)n, (const char*)data);
  JsonDocument doc;
  if (deserializeJson(doc, (const char*)data, n)) return sendAck("", 0, false, false, "bad_json", false);
  if (!doc.is<JsonObject>() || doc["v"] != 1) return sendAck("", 0, false, false, "bad_field", false);
  const char* type = doc["type"] | "";
#if SAFE_IDLE_ENABLE  // UNTESTED: real work from the gateway resets the inactivity timer
  if (!strcmp(type, "set_rule") || !strcmp(type, "set_inspect_ms") || !strcmp(type, "job")) safeidle::noteActivity();
#endif
  if (!strcmp(type, "set_rule")) handleSetRule(doc);
  else if (!strcmp(type, "set_inspect_ms")) handleSetInspect(doc);
  else if (!strcmp(type, "job")) handleJob(doc);
  else if (!strcmp(type, "ack") || !strcmp(type, "hb")) { /* nothing to do */ }
  else sendAck("", 0, false, false, "bad_type", false);
}

// Called every loop: finish the job when the inspection time has passed.
static void inspectionTick() {
  if (!busy) return;
  if (millis() - curStart < inspectMs) return;
  JobRec* rec = seenJobs.find(curJob);
  if (rec) {
    // THE VERDICT (Req. III): reject when (part_id + K) mod N == 0.
    rec->fail = (((uint64_t)curPart + curK) % curN) == 0;
    rec->finished = true;
    logf("VERDICT job=%lu part=%lu N=%lu K=%lu -> %s", (unsigned long)curJob, (unsigned long)curPart,
         (unsigned long)curN, (unsigned long)curK, rec->fail ? "FAIL" : "PASS");
    busy = false;
    sendResult(curJob, *rec);  // completion
  } else {
    busy = false;
  }
}

#if PROD_ENCRYPT
static uint8_t plainBuf[512];
#endif

// One complete length frame from the gateway. Plaintext JSON, or (UNTESTED, PROD_ENCRYPT) the
// gateway's hello first and then sealed frames. Any frame that fails -> close; the gateway reconnects.
static void onFrame(const uint8_t* data, size_t n) {
#if PROD_ENCRYPT
  if (!prodcrypt::ready()) {
    if (prodcrypt::takeHello(data, n)) {
      logf("ENCRYPT session up");
      return;
    }
    logf("ENCRYPT expected the gateway's hello, got something else (gateway without --encrypt-b?): closing");
    client.stop();
    return;
  }
  int m = prodcrypt::open(data, n, plainBuf, sizeof(plainBuf));
  if (m < 0) {
    logf("ENCRYPT frame failed authentication (forged, corrupted, replayed, reordered or wrong key): closing");
    client.stop();
    return;
  }
  handleMessage(plainBuf, (size_t)m);
#else
  handleMessage(data, n);
#endif
}

#if SAFE_IDLE_ENABLE
// UNTESTED. The safe actions: stop the job being inspected (it will never get a verdict) and forget
// N and K, so nothing runs on an old rule. Only a NEW set_rule (new cmd_id) makes B work again.
static void enterSafeIdle() {
  if (busy) {
    JobRec* rec = seenJobs.find(curJob);
    if (rec) rec->aborted = true;
    logf("SAFEIDLE job=%lu part=%lu stopped before its verdict", (unsigned long)curJob, (unsigned long)curPart);
    busy = false;
  }
  ruleSet = false;
}
#endif

static void connectWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);  // power save OFF: otherwise latency numbers are distorted
  WiFi.setHostname("station-b");
  WiFi.setAutoReconnect(true);
  logf("Joining Wi-Fi (network name from secrets.h, not printed) ...");
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
#if SAFE_IDLE_ENABLE
    safeidle::sleepCheck(false, benchLastMs);  // UNTESTED: may deep sleep if Wi-Fi stays away too long
#endif
    if (millis() - t0 > 20000) {
      logf("Wi-Fi not connected (status %d). Check secrets.h, hotspot is ON and on 2.4 GHz. Retrying.", (int)WiFi.status());
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASS);
      t0 = millis();
    }
  }
  WiFi.setSleep(false);
  logf("Wi-Fi OK. IP=%s RSSI=%d dBm", WiFi.localIP().toString().c_str(), WiFi.RSSI());
}

void setup() {
  logMutex = xSemaphoreCreateMutex();
  Serial.begin(115200);
  delay(500);
  logf("%s boot, firmware %s", DEV, FW_COMMIT);
#if SAFE_IDLE_ENABLE
  safeidle::begin();
#endif
#if PROD_ENCRYPT
  if (!prodcrypt::begin(PROD_KEY_HEX)) {  // never fall back to plaintext
    logf("ENCRYPT: PROD_KEY_HEX is not 32 hex characters. Production link stays OFF.");
    for (;;) delay(1000);
  }
  logf("ENCRYPT production link ON (UNTESTED). Gateway must run with --encrypt-b.");
#endif
  connectWifi();
  if (MDNS.begin("station-b")) logf("mDNS name: station-b.local");
  server.begin();
  server.setNoDelay(true);
  logf("TCP server listening on port %u", PORT_PROD);
  benchStart();
  otaStart();
}

void loop() {
  // A wireless update is being written: no production. Close the link so the gateway sees B
  // disconnect (-> Fault, unfinished jobs not counted) and refuse new connections until reboot.
  if (otaActive) {
    if (client) {
      logf("OTA: closing the production link");
      client.stop();
    }
    WiFiClient nc = server.accept();
    if (nc) nc.stop();
    delay(10);
    return;
  }

  // A new connection from the gateway replaces the old one (the old one may be half-dead).
  WiFiClient nc = server.accept();
  if (nc) {
    if (client) client.stop();
    client = nc;
    client.setNoDelay(true);  // TCP_NODELAY on
    decoder = s7::LenFrameDecoder(rxBuf, sizeof(rxBuf));
    lastHb = millis();
    logf("Gateway connected from %s", client.remoteIP().toString().c_str());
#if PROD_ENCRYPT  // UNTESTED: new connection = new session id, counters back to 0; send our hello
    prodcrypt::newSession();
    uint8_t h[prodcrypt::HELLO_LEN], f[2 + prodcrypt::HELLO_LEN];
    size_t fn = s7::lenframe_encode(h, prodcrypt::hello(h, sizeof(h)), f, sizeof(f));
    client.write(f, fn);
#endif
  }

  if (client && !client.connected()) {
    logf("Gateway disconnected");
    client.stop();
  }

  if (client && client.connected()) {
    int guard = 512;
    while (client && client.available() && guard--) {
      int r = decoder.feed((uint8_t)client.read());
      if (r > 0) onFrame(decoder.data(), (size_t)r);
      else if (r < 0) {  // bad length: stream out of sync -> close, gateway reconnects
        logf("Bad frame length: closing connection");
        client.stop();
        break;
      }
    }
    if (client && millis() - lastHb >= HB_PERIOD_MS) {
      lastHb = millis();
      sendHb();
    }
  }

#if SAFE_IDLE_ENABLE  // UNTESTED
  bool linkUp = WiFi.status() == WL_CONNECTED && client && client.connected();
#if PROD_ENCRYPT
  linkUp = linkUp && prodcrypt::ready();
#endif
  if (safeidle::tick(linkUp, busy) != safeidle::NONE) enterSafeIdle();
  safeidle::sleepCheck(linkUp, benchLastMs);
#endif

  inspectionTick();
  prodRuleSet = ruleSet;
  prodBusy = busy;
  delay(1);
}
