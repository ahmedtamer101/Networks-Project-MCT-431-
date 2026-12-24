// Test driver for the shared C++ protocol code. Runs on the PC (g++) and is used
// by gateway/tests/test_cpp_parity.py to compare C++ bytes with Python bytes.
// "-" stands for empty hex. Output is lowercase hex.
//   selftest
//   crc <hex> | atr <test_id> <seq> <len> | check <hex>
//   nak <test_id> <seq> <status> | nakcheck <hex> | respond <hex>
//   slip <hex> | unslip <hex> | len <hex> | unlen <hex>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <vector>

#include "../src/atr.h"
#include "../src/crc16.h"
#include "../src/lenframe.h"
#include "../src/slip.h"

using namespace s7;
typedef std::vector<uint8_t> Bytes;

static Bytes from_hex(const char* s) {
  Bytes b;
  if (strcmp(s, "-") == 0) return b;
  for (size_t i = 0; s[i] && s[i + 1]; i += 2) {
    char t[3] = {s[i], s[i + 1], 0};
    b.push_back((uint8_t)strtoul(t, NULL, 16));
  }
  return b;
}
static void print_hex(const uint8_t* p, size_t n) {
  if (n == 0) printf("-");
  for (size_t i = 0; i < n; i++) printf("%02x", p[i]);
}

static int selftest() {
  int fails = 0;
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); fails++; } } while (0)
  const uint8_t check[] = {'1','2','3','4','5','6','7','8','9'};
  CHECK(crc16_ccitt(check, 9) == 0x29B1);
  CHECK(crc16_ccitt(NULL, 0) == 0xFFFF);
  uint8_t f[ATR_MAX_FRAME];
  size_t n = atr_encode(f, sizeof f, 1, 0, 16);
  CHECK(n == 26);
  CHECK(atr_check(f, n).status == ATR_OK);
  f[10] ^= 1;  // corrupt payload byte after CRC was computed
  CHECK(atr_check(f, n).status == ATR_BAD_CRC);
  const uint8_t raw[] = {0x01, 0xC0, 0xDB, 0x02};
  uint8_t s[16];
  size_t sn = slip_encode(raw, 4, s, sizeof s);
  const uint8_t want[] = {0xC0, 0x01, 0xDB, 0xDC, 0xDB, 0xDD, 0x02, 0xC0};
  CHECK(sn == 8 && memcmp(s, want, 8) == 0);
  printf(fails ? "SELFTEST FAILED\n" : "SELFTEST OK\n");
  return fails ? 1 : 0;
}

int main(int argc, char** argv) {
  if (argc < 2) return 2;
  const char* cmd = argv[1];
  if (!strcmp(cmd, "selftest")) return selftest();
  if (!strcmp(cmd, "crc") && argc == 3) {
    Bytes b = from_hex(argv[2]);
    printf("%04x\n", crc16_ccitt(b.data(), b.size()));
  } else if (!strcmp(cmd, "atr") && argc == 5) {
    uint8_t f[ATR_MAX_FRAME];
    size_t n = atr_encode(f, sizeof f, (uint16_t)atoi(argv[2]), (uint32_t)strtoul(argv[3], NULL, 10),
                          (uint16_t)atoi(argv[4]));
    print_hex(f, n);
    printf("\n");
  } else if (!strcmp(cmd, "check") && argc == 3) {
    Bytes b = from_hex(argv[2]);
    AtrInfo i = atr_check(b.data(), b.size());
    printf("%d %u %u %u\n", (int)i.status, i.test_id, (unsigned)i.seq, i.payload_len);
  } else if (!strcmp(cmd, "nak") && argc == 5) {
    uint8_t f[ATR_NAK_LEN];
    size_t n = atr_nak_encode(f, sizeof f, (uint16_t)atoi(argv[2]), (uint32_t)strtoul(argv[3], NULL, 10),
                              (AtrStatus)atoi(argv[4]));
    print_hex(f, n);
    printf("\n");
  } else if (!strcmp(cmd, "nakcheck") && argc == 3) {
    Bytes b = from_hex(argv[2]);
    AtrInfo i;
    if (atr_nak_decode(b.data(), b.size(), &i))
      printf("ok %d %u %u\n", (int)i.status, i.test_id, (unsigned)i.seq);
    else
      printf("bad\n");
  } else if (!strcmp(cmd, "respond") && argc == 3) {
    Bytes b = from_hex(argv[2]);
    uint8_t out[1024];
    size_t n = atr_respond(b.data(), b.size(), out, sizeof out);
    print_hex(out, n);
    printf("\n");
  } else if (!strcmp(cmd, "slip") && argc == 3) {
    Bytes b = from_hex(argv[2]);
    Bytes out(b.size() * 2 + 2);
    size_t n = slip_encode(b.data(), b.size(), out.data(), out.size());
    print_hex(out.data(), n);
    printf("\n");
  } else if (!strcmp(cmd, "unslip") && argc == 3) {
    Bytes b = from_hex(argv[2]);
    uint8_t buf[512];
    SlipDecoder d(buf, sizeof buf);
    int errors = 0;
    for (size_t k = 0; k < b.size(); k++) {
      int r = d.feed(b[k]);
      if (r > 0) { printf("frame "); print_hex(d.data(), (size_t)r); printf("\n"); }
      else if (r < 0) errors++;
    }
    printf("errors %d\n", errors);
  } else if (!strcmp(cmd, "len") && argc == 3) {
    Bytes b = from_hex(argv[2]);
    Bytes out(b.size() + 2);
    size_t n = lenframe_encode(b.data(), b.size(), out.data(), out.size());
    print_hex(out.data(), n);
    printf("\n");
  } else if (!strcmp(cmd, "unlen") && argc == 3) {
    Bytes b = from_hex(argv[2]);
    uint8_t buf[512];
    LenFrameDecoder d(buf, sizeof buf);
    for (size_t k = 0; k < b.size(); k++) {
      int r = d.feed(b[k]);
      if (r > 0) { printf("frame "); print_hex(d.data(), (size_t)r); printf("\n"); }
      else if (r < 0) { printf("ERR\n"); break; }
    }
    printf("end\n");
  } else {
    return 2;
  }
  return 0;
}
