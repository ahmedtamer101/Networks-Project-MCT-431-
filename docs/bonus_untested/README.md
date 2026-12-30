# Bonus work: encryption and safe idle (tested), deep sleep (UNTESTED)

> **Deep sleep is UNTESTED:** never built or run. Do **not** present it as a working feature.
> Encryption and safe idle were tested on 2026-12-24: see section 4 of [encryption.md](encryption.md) and
> [safe_idle.md](safe_idle.md). The folder name is historical.

| Item | What it is | Code | Default |
|---|---|---|---|
| [Safe idle + deep sleep](safe_idle.md) | Station B stops safely when the gateway link drops or nothing happens for a long time. Optional deep sleep with timer wake. | `firmware/station_b/src/safe_idle.*`, guarded parts of `main.cpp` and `bench.*` | ON (deep sleep OFF) |
| [Encryption B <-> gateway](encryption.md) | AES-128-GCM on the production link (TCP 5000), pre-shared key. | `firmware/station_b/src/prodcrypt.*`, `gateway/s7gw/prodcrypt.py`, `TcpLink` in `gateway/s7gw/links.py`, `gateway/make_prod_key.py`, `gateway/tests/test_prodcrypt.py` | OFF |
| [Two separate networks](two_networks.md) | Design note only. No code. | none | n/a |

All switches are in `firmware/station_b/include/bonus_config.h` (firmware) and the `--encrypt-b` flag (gateway).
Safe idle is switched on in `platformio.ini`; encryption is switched on when flashing (encryption.md section 3).

## Status (2026-12-24)

| Step | Safe idle | Deep sleep | Encryption |
|---|---|---|---|
| Firmware compiled with the feature on | yes | **no** | yes |
| Run on the boards | yes | **no** | yes |
| Test record filled in | yes | **no** | yes (latency not measured) |
