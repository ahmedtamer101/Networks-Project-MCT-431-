// Application Test Record (ATR), big-endian:
//   test_id(2) seq(4) payload_len(2) payload(payload_len) crc16(2)
// payload[i] = (seq + i) mod 256.  crc16 covers header + payload.
// payload_len must be 16, 64 or 128.
// A receiver that finds a bad record may answer with a 9-byte NAK:
//   test_id(2) seq(4) status(1) crc16(2)     (crc over the first 7 bytes)
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace s7 {

enum AtrStatus : uint8_t {
  ATR_OK = 0,
  ATR_TOO_SHORT = 1,   // fewer than 10 bytes
  ATR_BAD_LENGTH = 2,  // payload_len not 16/64/128, or frame size does not match it
  ATR_BAD_CRC = 3,
  ATR_BAD_PAYLOAD = 4  // CRC fine but payload != regenerated payload
};

const size_t ATR_HEADER_LEN = 8;
const size_t ATR_CRC_LEN = 2;
const size_t ATR_MAX_PAYLOAD = 128;
const size_t ATR_MAX_FRAME = ATR_HEADER_LEN + ATR_MAX_PAYLOAD + ATR_CRC_LEN;  // 138
const size_t ATR_NAK_LEN = 9;

struct AtrInfo {
  AtrStatus status;
  uint16_t test_id;      // parsed whenever len >= 8, else 0
  uint32_t seq;          // parsed whenever len >= 8, else 0
  uint16_t payload_len;  // parsed whenever len >= 8, else 0
};

bool atr_len_valid(uint16_t payload_len);

// Build a record into out. Returns bytes written, or 0 if payload_len is not
// valid or cap is too small.
size_t atr_encode(uint8_t* out, size_t cap, uint16_t test_id, uint32_t seq,
                  uint16_t payload_len);

// Validate a received record: length, CRC, then payload regenerated from seq.
AtrInfo atr_check(const uint8_t* frame, size_t len);

// NAK helpers. atr_nak_decode returns true only if the NAK is 9 bytes, has a
// good CRC and a status of 1..4; info->status is the status reported by the peer.
size_t atr_nak_encode(uint8_t* out, size_t cap, uint16_t test_id, uint32_t seq,
                      AtrStatus status);
bool atr_nak_decode(const uint8_t* frame, size_t len, AtrInfo* info);

// Benchmark responder (what ESP32 A and B do with every request): a good record is
// copied back unchanged (echo); anything else gets a 9-byte NAK with the status.
// Returns bytes written to out, or 0 if cap is too small.
size_t atr_respond(const uint8_t* in, size_t len, uint8_t* out, size_t cap);

}  // namespace s7
