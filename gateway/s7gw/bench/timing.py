"""Accurate timing on Windows for the benchmark thread.

All times come from ONE clock: time.perf_counter() on the gateway PC (monotonic, sub-microsecond
resolution). We never subtract two devices' clocks.

Pacing: plain time.sleep() on Windows can wake up to ~15 ms late (default timer tick). So during a
benchmark we (1) ask Windows for a 1 ms timer (timeBeginPeriod), (2) sleep until about 1.5 ms before
the target time and (3) busy-wait the rest. The send-time error is recorded for every message
(t_send - t_sched) so the pacing accuracy is evidence, not a claim."""
import ctypes
import sys
import time

now = time.perf_counter

SPIN_S = 0.0015  # busy-wait the last 1.5 ms before a send


def sleep_until(t: float):
    while True:
        rem = t - now()
        if rem <= 0:
            return
        if rem > SPIN_S + 0.0005:
            time.sleep(rem - SPIN_S)
        else:
            time.sleep(0)  # give the other threads the GIL, then check again


class PreciseTiming:
    """with PreciseTiming(): ...  -> 1 ms Windows timer, higher thread priority, shorter GIL switch
    interval (so the serial reader / MQTT threads get the CPU quickly). All undone on exit."""

    def __enter__(self):
        self._old_switch = sys.getswitchinterval()
        sys.setswitchinterval(0.0005)
        self._win = sys.platform == "win32"
        if self._win:
            try:
                ctypes.windll.winmm.timeBeginPeriod(1)
                k = ctypes.windll.kernel32
                self._thread = k.GetCurrentThread()
                self._old_prio = k.GetThreadPriority(self._thread)
                k.SetThreadPriority(self._thread, 2)  # THREAD_PRIORITY_HIGHEST (not time-critical)
            except (AttributeError, OSError):
                self._win = False
        return self

    def __exit__(self, *exc):
        sys.setswitchinterval(self._old_switch)
        if self._win:
            ctypes.windll.kernel32.SetThreadPriority(self._thread, self._old_prio)
            ctypes.windll.winmm.timeEndPeriod(1)
        return False
