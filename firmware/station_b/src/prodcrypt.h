// UNTESTED. Optional encryption of the production link B <-> gateway (TCP 5000), branch bonus-untested.
// Never built or run. Compiled only when PROD_ENCRYPT=1 (include/bonus_config.h).
// Must match gateway/s7gw/prodcrypt.py byte for byte. Spec: docs/bonus_untested/encryption.md
//
// Inside the normal 2-byte length frame:
//   hello (both sides send one, plaintext, first frame after connect):  "S7E1" + session_id(8 random bytes)
//   every later frame:  nonce(12 random bytes) + ciphertext(n) + tag(16)          (AES-128-GCM)
//   associated data (authenticated, not sent): dir(1) + sid_b(8) + sid_g(8) + seq(4, big-endian)
//     dir = 'B' for frames B sends, 'G' for frames the gateway sends; seq = 0,1,2.. per direction
//   -> a frame from another connection, the other direction, an old frame or a reordered frame fails.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace prodcrypt {

const size_t SID_LEN = 8;
const size_t HELLO_LEN = 4 + SID_LEN;
const size_t NONCE_LEN = 12;
const size_t TAG_LEN = 16;
const size_t OVERHEAD = NONCE_LEN + TAG_LEN;

bool begin(const char* keyHex);  // 32 hex chars (16-byte key). false = bad key: do not run
void newSession();               // on every new TCP connection: fresh sid_b, counters 0, no peer yet
size_t hello(uint8_t* out, size_t cap);      // B's hello frame body. Returns HELLO_LEN (0 if cap small)
bool takeHello(const uint8_t* in, size_t n); // the gateway's hello. false = not a hello
bool ready();                                // both hellos exchanged: seal/open allowed
// Encrypt n plaintext bytes into out. Returns n + OVERHEAD, 0 on error.
size_t seal(const uint8_t* pt, size_t n, uint8_t* out, size_t cap);
// Decrypt one frame body. Returns the plaintext length, or -1 (forged, corrupted, replayed,
// reordered, wrong key, too short). On -1 the caller must close the connection.
int open(const uint8_t* in, size_t n, uint8_t* out, size_t cap);

}  // namespace prodcrypt
