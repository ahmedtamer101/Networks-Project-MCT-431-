"""Helpers for the hardware tests. Everything is written into the gateway's own event log, so all
times are on ONE clock (the gateway PC's perf_counter). We never subtract two devices' clocks.

  SerialTap     reads a board's USB debug text (station B only: A's port is the production link).
                Logs 'port_lost' when the board is unplugged (USB power gone) and 'port_open' when it is back.
  HotspotWatch  logs 'down'/'up' when the PC's hotspot address (192.168.137.1) disappears/returns,
                i.e. the moment the Wi-Fi network is switched off/on.
"""
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time

import serial

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "gateway"))
from s7gw.eventlog import EventLog  # noqa: E402


class MemLog(EventLog):
    """EventLog that also keeps every record in memory, so a test can check its own results."""

    def __init__(self, path, echo=True):
        super().__init__(path, echo)
        self.recs = []

    def write(self, link, direction, **fields):
        rec = super().write(link, direction, **fields)
        self.recs.append(rec)
        return rec


class SerialTap:
    def __init__(self, port, log, name="b_serial"):
        self.port, self.log, self.name = port, log, name
        self._stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self._stop = True
        self.thread.join(2.0)  # let the thread finish before the log file is closed

    def _run(self):
        ser, ever_open = None, False
        while not self._stop:
            if ser is None:
                try:
                    s = serial.Serial()
                    s.port, s.baudrate, s.timeout = self.port, 115200, 0.1
                    s.dtr = False  # do not reset the board when the port opens
                    s.rts = False
                    s.open()
                    ser = s
                    self.log.write(self.name, "evt", event="port_open", port=self.port, first=not ever_open)
                    ever_open = True
                except (serial.SerialException, OSError):
                    time.sleep(0.1)
                    continue
            try:
                line = ser.readline()
            except (serial.SerialException, OSError) as e:
                self.log.write(self.name, "evt", event="port_lost", port=self.port, err=str(e)[:80])
                try:
                    ser.close()
                except Exception:
                    pass
                ser = None
                continue
            if line:
                text = line.decode("utf-8", "replace").rstrip()
                text = re.sub(r"Joining Wi-Fi '.*?'", "Joining Wi-Fi '<redacted>'", text)  # never log the SSID
                self.log.write(self.name, "rx", text=text)
        if ser:
            ser.close()


class HotspotWatch:
    def __init__(self, log, addr="192.168.137.1"):
        self.log, self.addr = log, addr
        self._stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self._stop = True
        self.thread.join(2.0)  # let the thread finish before the log file is closed

    def _present(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind((self.addr, 0))  # only works while this PC owns the address (hotspot on)
            return True
        except OSError:
            return False
        finally:
            s.close()

    def _run(self):
        last = None
        while not self._stop:
            up = self._present()
            if up != last:
                self.log.write("hotspot", "evt", event="up" if up else "down", addr=self.addr, first=last is None)
                last = up
            time.sleep(0.05)


def git_info():
    def g(*args):
        try:
            return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:
            return "?"
    return {"firmware_commit": g("log", "-1", "--format=%h", "--", "firmware"),
            "gateway_commit": g("describe", "--always", "--dirty")}


def first(recs, pred, after=None):
    """Time of the first record matching pred (optionally after time `after`), else None."""
    for r in recs:
        if (after is None or r["t"] > after) and pred(r):
            return r["t"]
    return None


def dump(obj):
    return json.dumps(obj, indent=1)
