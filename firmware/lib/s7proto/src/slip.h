// SLIP framing (RFC 1055) for the USB serial link.
//   END = 0xC0, ESC = 0xDB, ESC_END = 0xDC, ESC_ESC = 0xDD
// A frame on the wire is:  END + escaped(data) + END
//   data byte 0xC0 -> 0xDB 0xDC      data byte 0xDB -> 0xDB 0xDD
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace s7 {

const uint8_t SLIP_END = 0xC0;
const uint8_t SLIP_ESC = 0xDB;
const uint8_t SLIP_ESC_END = 0xDC;
const uint8_t SLIP_ESC_ESC = 0xDD;

// Worst case output size for n input bytes: 2 + 2*n.
// Returns bytes written, or 0 if cap is too small.
size_t slip_encode(const uint8_t* in, size_t n, uint8_t* out, size_t cap);

// Byte-at-a-time decoder. The caller owns the buffer.
//   feed() returns  >0 : a good frame of that many bytes is in data()
//                    0 : nothing complete yet (also: empty frame ignored)
//                   -1 : a bad frame just ended (bad escape or too long); it is dropped
class SlipDecoder {
 public:
  SlipDecoder(uint8_t* buf, size_t cap) : buf_(buf), cap_(cap) {}
  int feed(uint8_t b);
  const uint8_t* data() const { return buf_; }

 private:
  uint8_t* buf_;
  size_t cap_;
  size_t len_ = 0;
  bool esc_ = false;
  bool bad_ = false;
};

}  // namespace s7
