# Two separate networks: PROTOTYPE, not integrated

> **This is a proof of concept only.** It is not connected to the gateway, to station B, or to production or
> benchmark mode, and it is not part of the Milestone 2 system. It only shows that a board on one IP network and a
> laptop on another can exchange messages through a broker.

```
 station_a board ))) phone hotspot ── mobile network ── public MQTT broker ── home/lab Wi-Fi (((  laptop
                                                        (TLS, port 8883)
```

- Broker: `broker.hivemq.com:8883`, a public test broker with no account. **Anyone can use it**, so only test
  data is sent, on a random topic. TLS protects the path to the broker; the broker itself can read the messages.
- Messages: the laptop publishes `ping <run>-<seq>`, the board replies `pong <run>-<seq>`, QoS 0, one at a time.
- Round-trip time is measured on the laptop only (`time.perf_counter`), through the broker.
- "Networks differ" is shown by: different subnets, different Wi-Fi names, and no direct ping from the laptop to
  the board's IP. The board's IP is read from its USB serial text; no message goes over the cable.

## Run it

This **replaces station A's firmware**. Flash A again from `firmware/station_a` afterwards.

1. `python make_secrets.py` (in this folder), then type the phone hotspot's name and password into
   `sketch/include/secrets.h` (git-ignored, never commit it). The hotspot must be 2.4 GHz.
2. Keep the laptop on a different Wi-Fi with internet.
3. `pio run -d sketch -t upload` (close any serial monitor first).
4. `python ping_reply.py` (needs `paho-mqtt`, `pyserial`). Results are saved in `results/`.

## Result

See the files in `results/`. No result there means it has not been run successfully.

## Not done

No integration with the gateway, no authentication of the two ends, no duplicate or stale protection, no
comparison with the project's six protocols. These numbers depend on the mobile network and the public broker
and must not be compared with the benchmark results.
