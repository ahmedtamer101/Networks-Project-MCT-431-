#include "lenframe.h"

namespace s7 {

size_t lenframe_encode(const uint8_t* in, size_t n, uint8_t* out, size_t cap) {
  if (n == 0 || n > 65535 || cap < n + 2) return 0;
  out[0] = (uint8_t)(n >> 8);
  out[1] = (uint8_t)n;
  for (size_t i = 0; i < n; i++) out[2 + i] = in[i];
  return n + 2;
}

int LenFrameDecoder::feed(uint8_t b) {
  if (hdr_ == 0) {
    want_ = (size_t)b << 8;
    hdr_ = 1;
    return 0;
  }
  if (hdr_ == 1) {
    want_ |= b;
    hdr_ = 2;
    have_ = 0;
    if (want_ == 0 || want_ > cap_) {
      hdr_ = 0;
      return -1;
    }
    return 0;
  }
  buf_[have_++] = b;
  if (have_ == want_) {
    hdr_ = 0;
    return (int)want_;
  }
  return 0;
}

}  // namespace s7
