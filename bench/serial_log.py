"""Save everything a board prints on its USB serial port to a text file (with a PC timestamp per line).
Use it for station B (its serial port is only for debug text). Do NOT use it on station A while the
gateway runs: A's port carries SLIP frames and only one program can open the port.
Run:  python bench/serial_log.py COM5 results/logs/station_b_serial.txt 60   (seconds; 0 = until Ctrl+C)"""
import re
import sys
import time
from datetime import datetime

import serial

port, out, secs = sys.argv[1], sys.argv[2], float(sys.argv[3])
s = serial.Serial()
s.port, s.baudrate, s.timeout = port, 115200, 0.2
s.dtr = False  # do not reset the board when we open the port
s.rts = False
s.open()
end = time.time() + secs if secs > 0 else None
with open(out, "w", encoding="utf-8", buffering=1) as f:
    f.write(f"# serial log of {port} @115200, started {datetime.now().isoformat(timespec='seconds')}\n")
    try:
        while end is None or time.time() < end:
            line = s.readline()
            if line:
                text = re.sub(r"Joining Wi-Fi '.*?'", "Joining Wi-Fi '<redacted>'", line.decode('utf-8', 'replace').rstrip())
                f.write(f"{datetime.now().isoformat(timespec='milliseconds')} {text}\n")
    except KeyboardInterrupt:
        pass
