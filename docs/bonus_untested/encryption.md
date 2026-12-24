# Optional encryption of the production link B <-> gateway

> **UNTESTED.** Written on branch `bonus-untested`. The firmware was never compiled or flashed, the gateway was
> never run with it, and the Python unit tests in `gateway/tests/test_prodcrypt.py` were written but **not run**.
> No latency or throughput numbers exist for the encrypted link. Off by default. Not a working Milestone 2 feature.

## 1. Scope

- Only the **production link**: TCP port 5000 between the gateway and station B (jobs, results, commands, heartbeats).
- **Not** encrypted: the USB serial link to A, and the benchmark ports (TCP 5001, UDP 5002, MQTT, Modbus 502). The Milestone 2 benchmark results are for plaintext and stay valid as they are.
- MQTT to the operator already has its own authentication (Mosquitto passwords + ACL). That is unchanged.

## 2. Wire format

The normal 2-byte big-endian length frame (`docs/messages.md`) stays. Only its body changes.

| Frame | Body |
|---|---|
| hello (first frame from each side, plaintext) | `"S7E1"` (4 bytes) + session id (8 random bytes) = 12 bytes |
| every later frame | nonce (12 random bytes) + ciphertext (same length as the JSON) + GCM tag (16 bytes) |

- Cipher: **AES-128-GCM**, pre-shared 16-byte key.
- Associated data (checked by the tag, not sent): `dir (1) + sid_b (8) + sid_g (8) + seq (4, big-endian)` = 21 bytes.
  `dir` is `'B'` (0x42) for frames B sends and `'G'` (0x47) for frames the gateway sends. `seq` counts 0, 1, 2 … per direction and per connection.
- Overhead: 28 bytes per frame, plus one 12-byte hello per side per connection. JSON up to 256 bytes still fits in B's 512-byte receive buffer.

What this blocks, if it works as designed (each is a unit test, not run yet):

| Attack or fault | Why it fails |
|---|---|
| Read jobs, verdicts or N/K on the air | encrypted |
| Change a byte | tag check fails |
| Replay an old frame (same or older connection) | `seq` or session ids differ |
| Reorder or drop a frame | the next frame has the wrong `seq` |
| Send a gateway frame back to the gateway | `dir` differs |
| Wrong key | tag check fails |

Any failed frame closes the connection, and the gateway reconnects. The existing protections (ids, duplicates, stale results, heartbeats) still run on top, unchanged.

## 3. How to turn it on

1. Make the key (never printed; both files are git-ignored):
   `python gateway/make_prod_key.py`
   It writes `"prod_key"` to `gateway/secrets.json` and `#define PROD_KEY_HEX` to `firmware/station_b/include/secrets.h`.
   `mosquitto/make_users.py --force` rewrites `secrets.json` and deletes `prod_key`. Run `make_prod_key.py` again after it.
2. In `firmware/station_b/platformio.ini` under `build_flags` add `-DPROD_ENCRYPT=1`, then build and flash B.
3. Start the gateway with `--encrypt-b` (both `python -m s7gw.server` and `python -m s7gw`).

If only one side has it on, nothing is ever accepted. Each side logs why:
- gateway: `crypto_fail` "expected the peer's hello" (B is plaintext) or "no hello from B",
- B: `ENCRYPT expected the gateway's hello, got something else` (gateway without `--encrypt-b`).

Neither side falls back to plaintext. B with a bad key refuses to start the production link.

## 4. Test plan (not done yet)

| # | Test | Expected (to be checked) | Result |
|---|---|---|---|
| 1 | `python -I -m unittest discover -s gateway/tests -t gateway -v` | all tests pass, including `test_prodcrypt.py` | not run |
| 2 | Build B with `PROD_ENCRYPT=0` and compare with master (20-part batch, `bench/verify_run.py`) | identical behaviour | not run |
| 3 | Both sides on: 20-part batch N=7 K=3 | completes; `encrypted_session_up` in the gateway log | not run |
| 4 | Wireshark on port 5000 | no readable JSON after the two hello frames | not run |
| 5 | One side on, the other off | no heartbeat accepted; log lines from section 3 | not run |
| 6 | Wrong key in B | `crypto_fail` on the gateway, reconnect loop, no job sent | not run |
| 7 | Latency: same run with and without encryption | to be **measured**. No number is claimed here | not run |

Test 1 checks Python only. Nothing checks yet that the C++ and the Python build the same associated data. Test 3 is the first test that would catch a mismatch.

## 5. Known limits

- Pre-shared key, no key exchange: no forward secrecy. Anyone who can read B's flash over USB can read the key.
- Random 96-bit nonces: safe for far more messages than this project sends with one key (the usual limit is 2^32).
- This protects the link. It does not authenticate the operator; that stays the job of MQTT auth and the command token.
