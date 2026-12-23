// TCP framing: 2-byte big-endian length, then that many bytes.
//   [len_hi][len_lo][ ...len bytes... ]
// len counts only the bytes after the prefix. len must be 1..cap.
// If the decoder reports an error the stream is out of sync: close the connection.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace s7 {

// Returns bytes written (2 + n), or 0 if n is 0, n > 65535 or cap too small.
size_t lenframe_encode(const uint8_t* in, size_t n, uint8_t* out, size_t cap);

//   feed() returns  >0 : a complete message of that many bytes is in data()
//                    0 : need more bytes
//                   -1 : bad length (0 or > cap). Decoder is reset; caller should drop the connection.
class LenFrameDecoder {
 public:
  LenFrameDecoder(uint8_t* buf, size_t cap) : buf_(buf), cap_(cap) {}
  int feed(uint8_t b);
  const uint8_t* data() const { return buf_; }

 private:
  uint8_t* buf_;
  size_t cap_;
  int hdr_ = 0;       // header bytes seen so far (0..2)
  size_t want_ = 0;   // body length from header
  size_t have_ = 0;   // body bytes received
};

}  // namespace s7
