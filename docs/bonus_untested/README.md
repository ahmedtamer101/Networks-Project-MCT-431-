# UNTESTED bonus work (branch `bonus-untested`)

> **UNTESTED.** Nothing in this folder or in the code it describes has been built, flashed or run on the boards.
> There are no measurements. Do **not** present any of it as a working feature in the Milestone 2 report.
> This branch must not be merged into `master` until each item has been tested and its test record filled in.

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
| Firmware compiled | **no** | **no** |
| Python unit tests run | n/a | **no** (written, not run) |
| Flashed and run on the boards | **no** | **no** |
| Test record filled in | **no** | **no** |

Not done on purpose: other sessions were using the boards, the COM ports, the broker and the PC for timing runs.
