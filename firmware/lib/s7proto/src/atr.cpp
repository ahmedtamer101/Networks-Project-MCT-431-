#include "atr.h"

#include "crc16.h"

namespace s7 {

static void put16(uint8_t* p, uint16_t v) {
  p[0] = (uint8_t)(v >> 8);
  p[1] = (uint8_t)v;
}
static void put32(uint8_t* p, uint32_t v) {
  p[0] = (uint8_t)(v >> 24);
  p[1] = (uint8_t)(v >> 16);
  p[2] = (uint8_t)(v >> 8);
  p[3] = (uint8_t)v;
}
static uint16_t get16(const uint8_t* p) { return (uint16_t)(((uint16_t)p[0] << 8) | p[1]); }
static uint32_t get32(const uint8_t* p) {
  return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

bool atr_len_valid(uint16_t n) { return n == 16 || n == 64 || n == 128; }

size_t atr_encode(uint8_t* out, size_t cap, uint16_t test_id, uint32_t seq,
                  uint16_t payload_len) {
  if (!atr_len_valid(payload_len)) return 0;
  size_t total = ATR_HEADER_LEN + payload_len + ATR_CRC_LEN;
  if (cap < total) return 0;
  put16(out, test_id);
  put32(out + 2, seq);
  put16(out + 6, payload_len);
  for (uint16_t i = 0; i < payload_len; i++) out[ATR_HEADER_LEN + i] = (uint8_t)(seq + i);
  put16(out + ATR_HEADER_LEN + payload_len, crc16_ccitt(out, ATR_HEADER_LEN + payload_len));
  return total;
}

AtrInfo atr_check(const uint8_t* f, size_t len) {
  AtrInfo info;
  info.status = ATR_OK;
  info.test_id = 0;
  info.seq = 0;
  info.payload_len = 0;
  if (len >= ATR_HEADER_LEN) {
    info.test_id = get16(f);
    info.seq = get32(f + 2);
    info.payload_len = get16(f + 6);
  }
  if (len < ATR_HEADER_LEN + ATR_CRC_LEN) { info.status = ATR_TOO_SHORT; return info; }
  if (!atr_len_valid(info.payload_len) ||
      len != ATR_HEADER_LEN + (size_t)info.payload_len + ATR_CRC_LEN) {
    info.status = ATR_BAD_LENGTH;
    return info;
  }
  size_t body = ATR_HEADER_LEN + info.payload_len;
  if (crc16_ccitt(f, body) != get16(f + body)) { info.status = ATR_BAD_CRC; return info; }
  for (uint16_t i = 0; i < info.payload_len; i++) {
    if (f[ATR_HEADER_LEN + i] != (uint8_t)(info.seq + i)) {
      info.status = ATR_BAD_PAYLOAD;
      return info;
    }
  }
  return info;
}

size_t atr_nak_encode(uint8_t* out, size_t cap, uint16_t test_id, uint32_t seq,
                      AtrStatus status) {
  if (cap < ATR_NAK_LEN) return 0;
  put16(out, test_id);
  put32(out + 2, seq);
  out[6] = (uint8_t)status;
  put16(out + 7, crc16_ccitt(out, 7));
  return ATR_NAK_LEN;
}

bool atr_nak_decode(const uint8_t* f, size_t len, AtrInfo* info) {
  if (len != ATR_NAK_LEN) return false;
  if (crc16_ccitt(f, 7) != get16(f + 7)) return false;
  if (f[6] < ATR_TOO_SHORT || f[6] > ATR_BAD_PAYLOAD) return false;
  info->test_id = get16(f);
  info->seq = get32(f + 2);
  info->payload_len = 0;
  info->status = (AtrStatus)f[6];
  return true;
}

size_t atr_respond(const uint8_t* in, size_t len, uint8_t* out, size_t cap) {
  AtrInfo info = atr_check(in, len);
  if (info.status != ATR_OK) return atr_nak_encode(out, cap, info.test_id, info.seq, info.status);
  if (cap < len) return 0;
  for (size_t i = 0; i < len; i++) out[i] = in[i];
  return len;
}

}  // namespace s7
