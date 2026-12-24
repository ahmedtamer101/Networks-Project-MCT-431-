// UNTESTED. Optional encryption of the production link (branch bonus-untested). Never built or run.
// See prodcrypt.h and docs/bonus_untested/encryption.md
#include "bonus_config.h"
#if PROD_ENCRYPT
#include "prodcrypt.h"
#include <Arduino.h>
#include <string.h>
#if __has_include(<esp_random.h>)
#include <esp_random.h>  // esp_random() moved here in newer ESP-IDF versions
#endif
#include "mbedtls/gcm.h"

namespace prodcrypt {

static const uint8_t MAGIC[4] = {'S', '7', 'E', '1'};
static const uint8_t DIR_B = 'B', DIR_G = 'G';

static mbedtls_gcm_context gcm;
static bool keyOk = false;
static uint8_t sidB[SID_LEN], sidG[SID_LEN];
static bool peerKnown = false;
static uint32_t txSeq = 0, rxSeq = 0;

static int hexVal(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

static void randomBytes(uint8_t* p, size_t n) {
  // esp_random() is the hardware random number generator (truly random while Wi-Fi is on).
  while (n) {
    uint32_t r = esp_random();
    for (int i = 0; i < 4 && n; i++, n--) *p++ = (uint8_t)(r >> (8 * i));
  }
}

static void makeAad(uint8_t aad[21], uint8_t dir, uint32_t seq) {
  aad[0] = dir;
  memcpy(aad + 1, sidB, SID_LEN);
  memcpy(aad + 1 + SID_LEN, sidG, SID_LEN);
  aad[17] = (uint8_t)(seq >> 24);
  aad[18] = (uint8_t)(seq >> 16);
  aad[19] = (uint8_t)(seq >> 8);
  aad[20] = (uint8_t)seq;
}

bool begin(const char* keyHex) {
  uint8_t key[16];
  if (!keyHex || strlen(keyHex) != 32) return false;
  for (int i = 0; i < 16; i++) {
    int hi = hexVal(keyHex[2 * i]), lo = hexVal(keyHex[2 * i + 1]);
    if (hi < 0 || lo < 0) return false;
    key[i] = (uint8_t)((hi << 4) | lo);
  }
  mbedtls_gcm_init(&gcm);
  keyOk = mbedtls_gcm_setkey(&gcm, MBEDTLS_CIPHER_ID_AES, key, 128) == 0;
  memset(key, 0, sizeof(key));
  return keyOk;
}

void newSession() {
  randomBytes(sidB, SID_LEN);
  memset(sidG, 0, SID_LEN);
  peerKnown = false;
  txSeq = rxSeq = 0;
}

size_t hello(uint8_t* out, size_t cap) {
  if (cap < HELLO_LEN) return 0;
  memcpy(out, MAGIC, 4);
  memcpy(out + 4, sidB, SID_LEN);
  return HELLO_LEN;
}

bool takeHello(const uint8_t* in, size_t n) {
  if (n != HELLO_LEN || memcmp(in, MAGIC, 4) != 0) return false;
  memcpy(sidG, in + 4, SID_LEN);
  peerKnown = true;
  return true;
}

bool ready() { return keyOk && peerKnown; }

size_t seal(const uint8_t* pt, size_t n, uint8_t* out, size_t cap) {
  if (!ready() || n == 0 || cap < n + OVERHEAD || txSeq == 0xFFFFFFFFUL) return 0;
  uint8_t aad[21];
  makeAad(aad, DIR_B, txSeq);
  uint8_t* nonce = out;
  uint8_t* ct = out + NONCE_LEN;
  uint8_t* tag = ct + n;
  randomBytes(nonce, NONCE_LEN);
  if (mbedtls_gcm_crypt_and_tag(&gcm, MBEDTLS_GCM_ENCRYPT, n, nonce, NONCE_LEN, aad, sizeof(aad), pt, ct,
                                TAG_LEN, tag) != 0)
    return 0;
  txSeq++;
  return n + OVERHEAD;
}

int open(const uint8_t* in, size_t n, uint8_t* out, size_t cap) {
  if (!ready() || n <= OVERHEAD) return -1;
  size_t m = n - OVERHEAD;
  if (cap < m) return -1;
  uint8_t aad[21];
  makeAad(aad, DIR_G, rxSeq);  // only the NEXT expected frame from the gateway is accepted
  const uint8_t* nonce = in;
  const uint8_t* ct = in + NONCE_LEN;
  const uint8_t* tag = ct + m;
  if (mbedtls_gcm_auth_decrypt(&gcm, m, nonce, NONCE_LEN, aad, sizeof(aad), tag, TAG_LEN, ct, out) != 0)
    return -1;
  rxSeq++;
  return (int)m;
}

}  // namespace prodcrypt
#endif  // PROD_ENCRYPT
