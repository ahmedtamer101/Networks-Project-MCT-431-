// Optional encryption of the production link (bonus). Tests: docs/bonus_untested/encryption.md section 4
// See prodcrypt.h and docs/bonus_untested/encryption.md
#include "bonus_config.h"
#if PROD_ENCRYPT
#include "prodcrypt.h"
#include <Arduino.h>
#include <string.h>
#if __has_include(<esp_random.h>)
#include <esp_random.h>  // esp_random() moved here in newer ESP-IDF versions
#endif
// PSA Crypto API: the public AES-GCM interface of mbedTLS 4 (mbedtls/gcm.h is private there).
#include "psa/crypto.h"

namespace prodcrypt {

static const uint8_t MAGIC[4] = {'S', '7', 'E', '1'};
static const uint8_t DIR_B = 'B', DIR_G = 'G';

static psa_key_id_t keyId = 0;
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
  if (psa_crypto_init() == PSA_SUCCESS) {
    psa_key_attributes_t attr = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_type(&attr, PSA_KEY_TYPE_AES);
    psa_set_key_bits(&attr, 128);
    psa_set_key_usage_flags(&attr, PSA_KEY_USAGE_ENCRYPT | PSA_KEY_USAGE_DECRYPT);
    psa_set_key_algorithm(&attr, PSA_ALG_GCM);
    keyOk = psa_import_key(&attr, key, sizeof(key), &keyId) == PSA_SUCCESS;
  }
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
  randomBytes(nonce, NONCE_LEN);
  size_t outLen = 0;  // PSA writes ciphertext followed by the 16-byte tag
  if (psa_aead_encrypt(keyId, PSA_ALG_GCM, nonce, NONCE_LEN, aad, sizeof(aad), pt, n, out + NONCE_LEN,
                       cap - NONCE_LEN, &outLen) != PSA_SUCCESS || outLen != n + TAG_LEN)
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
  size_t outLen = 0;  // PSA input is ciphertext followed by the tag
  if (psa_aead_decrypt(keyId, PSA_ALG_GCM, nonce, NONCE_LEN, aad, sizeof(aad), in + NONCE_LEN, n - NONCE_LEN,
                       out, cap, &outLen) != PSA_SUCCESS || outLen != m)
    return -1;
  rxSeq++;
  return (int)m;
}

}  // namespace prodcrypt
#endif  // PROD_ENCRYPT
