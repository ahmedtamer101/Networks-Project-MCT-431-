# Bonus work: encryption (tested), safe idle (UNTESTED)

> **Safe idle + deep sleep are UNTESTED:** never built or run with them switched on. Do **not** present them as a
> working feature. **Encryption** was tested on 2026-12-24, see [its test record](encryption.md#4-test-record-2026-12-24).

| Item | What it is | Code | Default |
|---|---|---|---|
| [Safe idle + deep sleep](safe_idle.md) | Station B stops safely when the gateway link drops or nothing happens for a long time. Optional deep sleep with timer wake. | `firmware/station_b/src/safe_idle.*`, guarded parts of `main.cpp` and `bench.*` | OFF |
| [Encryption B <-> gateway](encryption.md) | AES-128-GCM on the production link (TCP 5000), pre-shared key. | `firmware/station_b/src/prodcrypt.*`, `gateway/s7gw/prodcrypt.py`, `TcpLink` in `gateway/s7gw/links.py`, `gateway/make_prod_key.py`, `gateway/tests/test_prodcrypt.py` | OFF |
| [Two separate networks](two_networks.md) | Design note only. No code. | none | n/a |

All switches are in `firmware/station_b/include/bonus_config.h` (firmware) and the `--encrypt-b` flag (gateway).
With every switch off, station B and the gateway do exactly what `master` does.

## Status (2026-12-24)

| Step | Safe idle | Encryption |
|---|---|---|
| Code written | yes | yes |
| Firmware compiled with the feature on | **no** | yes |
| Python unit tests run | n/a | yes |
| Flashed and run on the boards with the feature on | **no** | yes |
| Test record filled in | **no** | yes (latency not measured) |

The safe idle code was merged together with encryption, switched off (`SAFE_IDLE_ENABLE=0`,
`SAFE_IDLE_DEEP_SLEEP=0`), so it is compiled out.
