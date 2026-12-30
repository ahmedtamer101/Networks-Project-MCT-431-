# Optional encryption of the production link B <-> gateway

> **Tested on the boards on 2026-12-24** (section 4), firmware commit `fa72432`. Optional bonus feature, **off by
> default**. No latency or throughput comparison was made. Safe idle has its own
> record in [safe_idle.md](safe_idle.md); deep sleep is untested.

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
2. Build and flash B with the switch, without editing `platformio.ini` (PowerShell):
   `$env:PLATFORMIO_BUILD_FLAGS="-DPROD_ENCRYPT=1"; pio run -d firmware/station_b -t upload; Remove-Item Env:PLATFORMIO_BUILD_FLAGS`
   Any later build **without** that variable (USB or OTA) puts plaintext firmware back on B.
3. Start the gateway with `--encrypt-b` (both `python -m s7gw.server` and `python -m s7gw`).

To turn it off: flash B without the variable and start the gateway without `--encrypt-b`.

If only one side has it on, nothing is ever accepted. Each side logs why:
- gateway: `crypto_fail` "expected the peer's hello" (B is plaintext) or "no hello from B",
- B: `ENCRYPT expected the gateway's hello, got something else` (gateway without `--encrypt-b`).

Neither side falls back to plaintext. B with a bad key refuses to start the production link.

## 4. Test record (2026-12-24)

Setup: station B over USB flashing (COM5), station A on COM6, Windows hotspot, gateway `python -m s7gw`,
20 parts, cycle 500 ms, inspection 300 ms, N=7, K=3. Firmware commit `fa72432`. Files are in `results/logs/`
(`*_crypt_*`) and `results/captures/` (port 5000 only).

| # | Test | Result | Evidence |
|---|---|---|---|
| 1 | Unit tests (`python -I -m unittest discover -s gateway/tests -t gateway`) | **pass**: 105 tests, including `test_prodcrypt.py` | rerun after the last code change |
| 2 | B built with `PROD_ENCRYPT=0`, 20-part batch | **pass**: 17 PASS, 3 FAIL (parts 4, 11, 18), `VERIFY: OK`, 0 resends; capture shows 77 readable JSON frames | `20261224_075513_crypt_off*` |
| 3 | Both sides on, 20-part batch | **pass**: same counts, `VERIFY: OK`, `encrypted_session_up`. Repeated after the wrong-key test with the same result | `20261224_075723_crypt_on*`, `20261224_080045_crypt_on_after_wrongkey*` |
| 4 | Port 5000 capture, both sides on (`bench/check_crypto_capture.py`, tshark) | **pass**: 2 hello frames, 77 sealed frames, 0 readable JSON, 0 marker words (`job_id`, `verdict`, ...) | same captures |
| 5a | Gateway on, B off | **pass**: `crypto_fail` "expected the peer's hello", reconnect loop, 0 jobs sent | `20261224_075548_crypt_gw_only*` |
| 5b | B on, gateway off | **pass**: 0 heartbeats accepted, 0 jobs sent. **Differs from section 3:** B did *not* log its "expected the gateway's hello" line, because this gateway sends nothing before a heartbeat. The line does appear when a plaintext frame is sent to B first | `20261224_075800_crypt_rejects*`, `20261224_075840_crypt_nohello_b_serial.txt` |
| 6 | Wrong key in B | **pass**: `crypto_fail` "authentication failed" (5 times in the loop), 0 heartbeats accepted, 0 jobs sent | `20261224_075943_crypt_wrongkey*` |
| 6b | Peer with a wrong key, and plaintext after the hello, sent to B (`bench/crypto_reject_test.py`) | **pass**: B closed both connections, no rule applied | `20261224_075800_crypt_rejects*` |
| 8 | After the merge: B built from `master` (`2d77f58`) with encryption on, gateway from `master` with `--encrypt-b` | **pass**: 17 PASS, 3 FAIL (parts 4, 11, 18), `VERIFY: OK`; capture 0 readable JSON, 0 marker words | `20261224_080324_crypt_on_master*` |
| 9 | Dashboard: `python -m s7gw.server --encrypt-b` (broker running), batch started with `POST /api/start`, results read from the WebSocket | **pass**: 17 PASS, 3 FAIL (parts 4, 11, 18), 20 part results pushed; log `VERIFY: OK` (N and K added to a copy of the log, the server does not write them in its header); capture 0 readable JSON | `20261224_080613_*`, `20261224_080610_crypt_dashboard.pcapng` |
| 10 | Dashboard with `--encrypt-b`, Benchmarking mode: one run, TCP, 64 B, 500 messages, 50 msg/s requested, B's benchmark port is plaintext | **pass**: 500/500 ok, 0 missing, 0 corrupted; achieved 48.856 msg/s, RTT median 11.201 ms, p95 23.072 ms. One run: not a comparison with anything | `results/bench/single_20261224_080835/`, `20261224_080830_*` |
| 11 | MQTT on the same server: wrong-token start, then start / pause / resume | **pass**: wrong token `rejected unauthorized` and logged (token shown as `***`); Paused at 6 parts produced and stayed at 6; resumed; 17 PASS, 3 FAIL, `VERIFY: OK` | `20261224_080830_*` |
| 7 | Latency with and without encryption | **not run**. No number is claimed | |

**Fault found while testing:** with `PROD_ENCRYPT=1` the firmware did not compile: `mbedtls/gcm.h` is private in
the installed mbedTLS 4. `prodcrypt.cpp` now uses the PSA Crypto API (same AES-128-GCM, same wire format).

Not tested: replayed or reordered frames on the real board (only in the Python unit tests), a long run,
encryption together with a benchmark run or an OTA update.

## 5. Known limits

- Pre-shared key, no key exchange: no forward secrecy. Anyone who can read B's flash over USB can read the key.
- Random 96-bit nonces: safe for far more messages than this project sends with one key (the usual limit is 2^32).
- This protects the link. It does not authenticate the operator; that stays the job of MQTT auth and the command token.
