#include "slip.h"

namespace s7 {

size_t slip_encode(const uint8_t* in, size_t n, uint8_t* out, size_t cap) {
  size_t o = 0;
  if (cap < 1) return 0;
  out[o++] = SLIP_END;
  for (size_t i = 0; i < n; i++) {
    uint8_t b = in[i];
    if (b == SLIP_END || b == SLIP_ESC) {
      if (o + 2 > cap) return 0;
      out[o++] = SLIP_ESC;
      out[o++] = (b == SLIP_END) ? SLIP_ESC_END : SLIP_ESC_ESC;
    } else {
      if (o + 1 > cap) return 0;
      out[o++] = b;
    }
  }
  if (o + 1 > cap) return 0;
  out[o++] = SLIP_END;
  return o;
}

int SlipDecoder::feed(uint8_t b) {
  if (b == SLIP_END) {
    int result = 0;
    if (esc_ || bad_) result = -1;        // frame was broken
    else if (len_ > 0) result = (int)len_;  // good frame
    // (len_ == 0 and not bad: empty frame, ignore)
    len_ = 0;
    esc_ = false;
    bad_ = false;
    return result;
  }
  if (bad_) return 0;  // skip the rest of a bad frame until the next END
  if (esc_) {
    esc_ = false;
    if (b == SLIP_ESC_END) b = SLIP_END;
    else if (b == SLIP_ESC_ESC) b = SLIP_ESC;
    else { bad_ = true; return 0; }
  } else if (b == SLIP_ESC) {
    esc_ = true;
    return 0;
  }
  if (len_ >= cap_) { bad_ = true; return 0; }
  buf_[len_++] = b;
  return 0;
}

}  // namespace s7
