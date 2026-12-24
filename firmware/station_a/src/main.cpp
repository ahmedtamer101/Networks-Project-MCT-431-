// station_a - Production station (ESP32 A).
// Talks to the gateway over the USB serial cable (COM port), SLIP-framed JSON (docs/messages.md 3, 5).
// IMPORTANT: this port carries ONLY SLIP frames once running. No debug text is printed here
// (it would look like corrupted frames). The gateway's log is the record of what A said.
// The "manufacturing" is trivial on purpose (Req. XI): a timer makes a virtual part every cycle_ms.
// Benchmark: a SLIP frame that does not start with '{' is an ATR record (docs/messages.md 2). A answers
// it at once: the same bytes back if the record is good, a 9-byte NAK if not. Nothing else changes.
#include <Arduino.h>
#include <ArduinoJson.h>
#include <atr.h>
#include <idtable.h>
#include <slip.h>

#ifndef FW_COMMIT
#define FW_COMMIT "unknown"
#endif

static const char* DEV = "station_a";
static const uint32_t HB_PERIOD_MS = 1000;
static const uint32_t ACK_TIMEOUT_MS = 1000;   // wait for the gateway's ack
static const int MAX_SENDS = 4;                // first send + 3 retries, same job_id
static const uint32_t QUEUE_FULL_WAIT_MS = 200;  // full-queue policy: A BLOCKS and retries the same part

enum State { ST_IDLE, ST_RUNNING, ST_PAUSED, ST_FAULT };
static const char* STATE_NAME[] = {"Idle", "Running", "Paused", "Fault"};
static State state = ST_IDLE;

static uint8_t rxBuf[512];
s7::SlipDecoder decoder(rxBuf, sizeof(rxBuf));

// ---- batch ----
static uint32_t target = 0, jobBase = 0;
static uint32_t made = 0;    // parts created so far
static uint32_t acked = 0;   // parts the gateway accepted
static uint32_t cycleMs = 500;
static uint32_t nextDue = 0;

// ---- the part waiting for the gateway's ack (at most one at a time) ----
static struct {
  bool active = false;
  uint32_t jobId = 0, partId = 0;
  uint32_t lastSend = 0;
  int sends = 0;
  bool queueFull = false;  // gateway said queue_full: wait, then resend (does not use up retries)
} pend;

struct CmdRec { const char* result = "applied"; };
static s7::IdTable<CmdRec, 32> seenCmds;

static uint32_t hbSeq = 0, lastHb = 0;

static void sendDoc(JsonDocument& doc) {
  char json[256];
  size_t n = serializeJson(doc, json, sizeof(json));
  uint8_t out[2 + 2 * 256];
  size_t m = s7::slip_encode((const uint8_t*)json, n, out, sizeof(out));
  if (m) Serial.write(out, m);
}

static void sendAck(uint32_t cmd, bool hasId, bool accepted, const char* reason, bool dup) {
  JsonDocument d;
  d["v"] = 1;
  d["type"] = "ack";
  if (hasId) d["cmd_id"] = cmd;
  d["status"] = accepted ? "accepted" : "rejected";
  if (!accepted) d["reason"] = reason;
  if (dup) d["dup"] = true;
  sendDoc(d);
}

static void sendDone(uint32_t cmd, const char* result) {
  JsonDocument d;
  d["v"] = 1;
  d["type"] = "done";
  d["cmd_id"] = cmd;
  d["result"] = result;
  sendDoc(d);
}

static void sendHb() {
  JsonDocument d;
  d["v"] = 1;
  d["type"] = "hb";
  d["dev"] = DEV;
  d["seq"] = hbSeq++;
  d["up_ms"] = (uint32_t)millis();
  d["state"] = STATE_NAME[state];
  d["fw"] = FW_COMMIT;  // firmware git commit, recorded with every benchmark run
  sendDoc(d);
}

// Benchmark responder: echo a good ATR, NAK a bad one. Never looks at production state.
static void handleAtr(const uint8_t* data, size_t n) {
  uint8_t resp[s7::ATR_MAX_FRAME];
  size_t m = s7::atr_respond(data, n, resp, sizeof(resp));  // a good record fits; a bad one gets a 9-byte NAK
  uint8_t out[2 + 2 * s7::ATR_MAX_FRAME];
  size_t k = s7::slip_encode(resp, m, out, sizeof(out));
  if (k) Serial.write(out, k);
}

static void sendPart() {
  JsonDocument d;
  d["v"] = 1;
  d["type"] = "part";
  d["job_id"] = pend.jobId;
  d["part_id"] = pend.partId;
  sendDoc(d);
  pend.lastSend = millis();
  pend.sends++;
}

static bool getU32(JsonVariantConst v, uint32_t& out) {
  if (!v.is<uint32_t>()) return false;
  out = v.as<uint32_t>();
  return true;
}

// Run a command that has been validated. Sends ack (acceptance) then done (completion).
static void handleCommand(const char* type, JsonDocument& doc) {
  uint32_t cmd;
  if (!getU32(doc["cmd_id"], cmd)) return sendAck(0, false, false, "bad_field", false);
  CmdRec* seen = seenCmds.find(cmd);
  if (seen) {  // duplicate: do not do it again
    sendAck(cmd, true, true, nullptr, true);
    sendDone(cmd, seen->result);
    return;
  }
  if (!strcmp(type, "start")) {
    uint32_t t, base;
    if (!getU32(doc["target"], t) || !getU32(doc["job_base"], base)) return sendAck(cmd, true, false, "bad_field", false);
    if (t < 1 || t > 65535 || (uint64_t)base + t > 0xFFFFFFFFull) return sendAck(cmd, true, false, "out_of_range", false);
    if (state != ST_IDLE) return sendAck(cmd, true, false, "bad_state", false);
    target = t; jobBase = base; made = 0; acked = 0; pend.active = false;
    nextDue = millis() + cycleMs;
    state = ST_RUNNING;
  } else if (!strcmp(type, "pause")) {
    if (state != ST_RUNNING) return sendAck(cmd, true, false, "bad_state", false);
    state = ST_PAUSED;
  } else if (!strcmp(type, "resume")) {
    if (state != ST_PAUSED) return sendAck(cmd, true, false, "bad_state", false);
    state = ST_RUNNING;
    nextDue = millis();
  } else if (!strcmp(type, "stop")) {
    if (state == ST_IDLE) return sendAck(cmd, true, false, "bad_state", false);
    state = ST_IDLE;
    pend.active = false;
  } else if (!strcmp(type, "set_cycle_ms")) {
    uint32_t ms;
    if (!getU32(doc["ms"], ms)) return sendAck(cmd, true, false, "bad_field", false);
    if (ms < 10 || ms > 60000) return sendAck(cmd, true, false, "out_of_range", false);
    cycleMs = ms;
  }
  seenCmds.add(cmd);
  sendAck(cmd, true, true, nullptr, false);  // acceptance
  sendDone(cmd, "applied");                   // completion (the change is in effect)
}

static void handleAck(JsonDocument& doc) {
  uint32_t job;
  if (!getU32(doc["job_id"], job)) return;                // not an ack for a part
  if (!pend.active || job != pend.jobId) return;          // old/duplicate ack: ignore
  const char* status = doc["status"] | "";
  if (!strcmp(status, "accepted")) {
    pend.active = false;
    acked++;
    if (acked >= target) state = ST_IDLE;  // all parts produced and accepted
  } else if (!strcmp(doc["reason"] | "", "queue_full")) {
    pend.queueFull = true;                 // BLOCK production: hold this part, ask again soon
    pend.lastSend = millis();
  } else {
    pend.active = false;                   // gateway refuses for another reason: safe state
    state = ST_FAULT;
  }
}

static void handleMessage(const uint8_t* data, size_t n) {
  if (data[0] != '{') return handleAtr(data, n);  // JSON always starts with '{'; an ATR never does
  JsonDocument doc;
  if (deserializeJson(doc, (const char*)data, n)) return sendAck(0, false, false, "bad_json", false);
  if (!doc.is<JsonObject>() || doc["v"] != 1) return sendAck(0, false, false, "bad_field", false);
  const char* type = doc["type"] | "";
  if (!strcmp(type, "ack")) handleAck(doc);
  else if (!strcmp(type, "hb") || !strcmp(type, "done") || !strcmp(type, "result")) { /* ignore */ }
  else if (!strcmp(type, "start") || !strcmp(type, "pause") || !strcmp(type, "resume") ||
           !strcmp(type, "stop") || !strcmp(type, "set_cycle_ms")) handleCommand(type, doc);
  else sendAck(0, false, false, "bad_type", false);
}

static void productionTick() {
  uint32_t now = millis();
  // 1. a part is waiting for its ack: resend or give up
  if (pend.active) {
    if (pend.queueFull) {
      if (now - pend.lastSend >= QUEUE_FULL_WAIT_MS) { pend.queueFull = false; sendPart(); pend.sends--; }
    } else if (now - pend.lastSend >= ACK_TIMEOUT_MS) {
      if (pend.sends >= MAX_SENDS) { pend.active = false; state = ST_FAULT; }  // no ack: safe state
      else sendPart();  // same job_id again
    }
    return;
  }
  // 2. make the next part when the cycle time is up
  if (state == ST_RUNNING && made < target && (int32_t)(now - nextDue) >= 0) {
    made++;
    pend.active = true;
    pend.partId = made;
    pend.jobId = jobBase + made;
    pend.sends = 0;
    pend.queueFull = false;
    nextDue = now + cycleMs;
    sendPart();
  }
}

void setup() {
  Serial.setRxBufferSize(1024);  // room for a few benchmark frames (a 128 B record is up to 278 bytes SLIP-encoded)
  Serial.begin(115200);
  delay(300);
  Serial.write(s7::SLIP_END);  // flush: ends any boot-ROM text so it cannot stick to our first frame
}

void loop() {
  while (Serial.available()) {
    int r = decoder.feed((uint8_t)Serial.read());
    if (r > 0) handleMessage(decoder.data(), (size_t)r);
  }
  if (state == ST_RUNNING || state == ST_PAUSED) productionTick();
  if (millis() - lastHb >= HB_PERIOD_MS) {
    lastHb = millis();
    sendHb();
  }
}
