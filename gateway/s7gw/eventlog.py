"""One JSON line per event: every message sent/received, plus delivery/acceptance/completion events.
Times: t = seconds on the gateway's monotonic clock (perf_counter) since the log opened;
wall = local clock, for humans only."""
import json
import threading
import time
from datetime import datetime


class EventLog:
    def __init__(self, path=None, echo=True):
        self.t0 = time.perf_counter()
        self.f = open(path, "w", encoding="utf-8", buffering=1) if path else None
        self.echo = echo
        self.lock = threading.Lock()  # test helpers may write from their own threads

    def now(self) -> float:
        return time.perf_counter() - self.t0

    def write(self, link: str, direction: str, **fields):
        rec = {"t": round(self.now(), 6), "wall": datetime.now().isoformat(timespec="milliseconds"),
               "link": link, "dir": direction, **fields}
        with self.lock:
            if self.f:
                self.f.write(json.dumps(rec, separators=(",", ":")) + "\n")
        return rec

    def say(self, text: str):
        """Human-readable line on the console (and in the log as dir=info)."""
        line = f"[{self.now():8.3f}] {text}"
        if self.echo:
            print(line, flush=True)
        self.write("gw", "info", text=text)

    def close(self):
        if self.f:
            self.f.close()
