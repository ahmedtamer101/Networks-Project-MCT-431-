# Capture 8: fault_disconnect_tcp
- Date: 2026-12-24, about 06:16 (local). Taken with `bench/captures/cap6_8_tcp_faults.py` (dumpcap); packet comments added with editcap (`python bench/captures/cap6_8_tcp_faults.py annotate`). The untouched capture is in `raw/`; the annotated file holds the same packets (checked: same count, same bytes).
- Interface Local Area Connection* 10 (hotspot), capture filter `host 192.168.137.132 and tcp port 5001`. Broker running. Firmware station_b `75c16fa`; gateway commit in the CSV `75ce732-dirty` (uncommitted capture tools at that time).
- Command (from `gateway`): same as capture 6 with `--campaign cap_disc --faults disconnect`.
- CSV: `results/bench/cap_disc/`: test_id 217, 20/20 ok, 3 planned disconnects (before seq 5, 12, 19), **recovery_s 0.035499, 0.063798, 0.041093** (gateway-started reconnect, not a real outage), achieved 9.937 msg/s.
- File: `20261224_fault_disconnect_tcp.pcapng`, 87 packets, 2.6 s. No resets.

## What the capture shows (repeated 3 times: packets 21-29, 49-56, 76-84)
- The gateway sends FIN (packets 21, 49, 76) and, less than 1 ms later, a SYN for a new connection (22, 50, 77); B answers SYN-ACK and the new connection carries the next request.
- First correct answer after the reconnect, measured from the FIN on the wire: 35.0 ms, 63.3 ms and 40.9 ms. The CSV says 35.5, 63.8 and 41.1 ms. They are close (the CSV is timed in Python from the close, Wireshark on the network card); the CSV is the only source for results.
- Packet 4 is a lone FIN-ACK from B on an old connection (stream 1) at the very start: B closing the connection of the previous benchmark run. It is not part of this run.
