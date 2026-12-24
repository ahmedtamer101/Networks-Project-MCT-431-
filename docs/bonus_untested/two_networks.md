# Design note: two separate networks (no code)

> **UNTESTED.** Design note only. Nothing here was built, configured or tried. Not part of the Milestone 2 setup or results.

## Idea

Split today's single hotspot network into two:

| Network | Members | Carries |
|---|---|---|
| **Device network** (today's Windows hotspot, 192.168.137.0/24) | ESP32 A (USB anyway), ESP32 B, gateway | production link (TCP 5000), benchmark traffic, B's MQTT benchmark login |
| **Operator network** (a second adapter: Ethernet or a second Wi-Fi/USB dongle) | gateway, operator PCs | HTTP/WebSocket page (8080), operator MQTT (status + commands) |

The gateway PC sits in both and is the **only** connection between them. It translates messages (it already does). It does **not** route packets between them.

```
 ESP32 B ))) [hotspot 192.168.137.1] GATEWAY PC [operator NIC 10.x.x.x] ---- operator PCs
 ESP32 A ===USB===^                    (no IP forwarding, no internet sharing between the two)
```

## Why

- An operator laptop (or anything else on that network) cannot reach B's ports at all. Today it can, if it joins the hotspot.
- Operator traffic (page refreshes, MQTT subscribers) cannot add load or delay to the device network, so benchmark timing would not depend on how many operators are watching.
- A problem on one side (for example a flooding laptop) stays on that side.

## What would change

1. **Gateway binding:** `--http-host` set to the operator adapter's IP instead of `0.0.0.0`. The link to B is outbound and already uses the hotspot.
2. **Mosquitto:** two `listener` lines, one per adapter IP. The existing password file and ACL stay as they are (device users and operator users are already separate).
3. **Windows:** no Internet Connection Sharing between the adapters, IP forwarding off (the default). Firewall: allow 8080 and the operator MQTT listener only on the operator adapter, and the device MQTT listener only on the hotspot adapter.
4. **Firmware:** nothing. B already talks only to the gateway's hotspot address.

## Costs and open questions

- Needs a second network adapter on the gateway PC.
- The Windows mobile hotspot is a form of internet sharing. Check that it does not forward between the hotspot and the operator adapter. A small separate access point for the devices would avoid the question.
- The gateway PC becomes a single point of failure for both networks. That is already true for the device network today.

## How it would be checked (not done)

From an operator PC: B's IP does not answer (ping, `Test-NetConnection -Port 5000`). The web page and operator MQTT still work. Repeat one benchmark condition and compare with the existing results.
