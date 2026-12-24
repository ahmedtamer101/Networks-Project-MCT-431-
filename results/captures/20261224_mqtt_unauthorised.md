# Capture 9: mqtt_unauthorised (Req. X)

- Date: 2026-12-24, about 06:18 (local). Taken with `bench/captures/cap9_mqtt_unauthorised.py` (dumpcap on the loopback adapter, filter `tcp port 1883`); comments added with editcap (`... annotate`). Raw copy in `raw/`; the annotated file has the same packets (checked).
- The gateway server (started before the capture, so its own login is not in the file) and the broker were running. Firmware station_b `75c16fa`; gateway code at commit `75ce732` plus the uncommitted capture tools.
- **No real password and no real token were used or captured**: the clients are the throwaway users `captop` (operator rights) and `captest` (benchmark rights only), and the token in the commands is the fake text `this-is-a-fake-token`. All files were searched for every real password and the real token: none found. (The `bench/mqtt_operator_test.py` script is not used for the capture because it logs in as the real operator and sends the real token.)
- File: `20261224_mqtt_unauthorised.pcapng`, 86 packets, 5.2 s. The packets on topic `s7/gw/status` (the gateway's status once per second) are background.

## What the capture shows
1. **Wrong token** (packets 20 -> 22 -> 28 -> 30): captop publishes a well-formed `start` command with the fake token on `s7/op/cmd`. The broker forwards it to the gateway (the gateway is the only place the token is checked). The gateway answers on `s7/op/ack` with `status rejected, reason unauthorized, detail "missing or wrong token", state Idle`. Nothing started.
2. **Malformed** (packets 40 -> 42 -> 48 -> 50): the body `this is not json {` is rejected with `reason bad_json`. Checked before the token, so this needs no token at all.
3. **No right to publish at all** (packets 59, 67, 69): captest connects and publishes on `s7/op/cmd`. The broker's PUBACK (packet 69) has **Reason Code "Not authorized (135)"** and nothing is forwarded: no packet reaches the gateway and no ack follows. This is the broker layer (ACL), separate from the gateway layer above.

## Where it is logged
- The gateway log of the rejects: `results/logs/20261224_061806_operator_cmds.jsonl`, wall time 06:18:41.129 (`action start, cmd_id 4000000001, status rejected, reason unauthorized`, the token is stored as `***`) and 06:18:41.635 (`reason bad_json, raw "this is not json {"`). Same moment as packets 20-28 and 40-48.
- The broker's log (`mosquitto/mosquitto.log`, git-ignored) shows the three client logins and logouts at 06:18:40-43, but **no line for the refused publish by captest**: at the log level in `mosquitto.conf` Mosquitto does not log a denied publish. The evidence for the broker layer is the PUBACK reason code 135 in this capture. This is a limitation of the log, not a problem of the test.
