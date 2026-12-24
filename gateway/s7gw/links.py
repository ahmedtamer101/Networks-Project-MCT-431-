"""The two physical links. Each one turns bytes into JSON dicts and back.
  SerialLink: USB serial to station A, SLIP framing.
  TcpLink:    Wi-Fi TCP to station B, 2-byte length framing, TCP_NODELAY on.
Both call  on_message(dict)  for every good JSON message and  on_down()  when the link is lost.
Junk (frames that are not valid JSON) is counted, never trusted, and logged as a COUNT: at most one
log line per second per link, with the number of pieces and one sample (see JunkCounter).
UNTESTED (branch bonus-untested): TcpLink can encrypt the link to B (crypto_key=..., gateway flag
--encrypt-b). Without a key it behaves exactly as on master. See docs/bonus_untested/encryption.md"""
import asyncio
import json
import socket
import threading
import time

import serial

from s7proto import SlipDecoder, LenFrameDecoder, slip_encode, lenframe_encode

from . import prodcrypt


class _BadLength(Exception):
    pass


async def _frames(reader, dec):
    """Yields complete length frames until the peer closes. Raises _BadLength if out of sync."""
    while True:
        data = await reader.read(1024)
        if not data:
            return
        for frame in dec.feed(data):
            yield frame
        if dec.error:
            raise _BadLength()


def _parse(raw: bytes):
    """bytes -> dict, or None if it is not a JSON object."""
    try:
        msg = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return msg if isinstance(msg, dict) else None


class JunkCounter:
    """Counts junk instead of logging every piece. The first piece after a quiet second is logged at
    once; more pieces in the same second are added up and logged as one line by flush()."""

    def __init__(self, link_name, log, period_s=1.0):
        self.name, self.log, self.period_s = link_name, log, period_s
        self.total = 0          # all junk pieces since the link object was made
        self._pending = 0       # not logged yet
        self._sample = None
        self._reasons = {}
        self._last_log = -1e9
        self._lock = threading.Lock()

    def add(self, raw: bytes, reason: str):
        with self._lock:
            self.total += 1
            self._pending += 1
            self._reasons[reason] = self._reasons.get(reason, 0) + 1
            if self._sample is None:
                self._sample = raw[:32]
        self.flush()

    def flush(self, force=False):
        with self._lock:
            now = time.perf_counter()
            if not self._pending or (not force and now - self._last_log < self.period_s):
                return
            rec = {"count": self._pending, "total": self.total, "reasons": self._reasons,
                   "sample_hex": self._sample.hex() if self._sample else ""}
            self._pending, self._sample, self._reasons, self._last_log = 0, None, {}, now
        self.log.write(self.name, "junk", **rec)


class SerialLink:
    """The reader thread decodes SLIP itself. JSON frames go to the asyncio loop (production).
    Other frames are benchmark records (ATR): they go straight to bench_sink(frame, t_rx) in the
    reader thread, with t_rx taken the moment the bytes were read, so no event-loop delay is
    added to the measured round-trip time. With no benchmark running they are junk."""
    name = "serial"
    SETTLE_S = 0.1  # after opening, bytes arriving this soon are thrown away too (old driver buffer)

    def __init__(self, port, baud, log, on_message, on_down, retry_s=0.25):
        self.port, self.baud, self.log = port, baud, log
        self.retry_s = retry_s  # how often to try to reopen a lost port
        self.on_message, self.on_down = on_message, on_down
        self.decoder = SlipDecoder(max_len=512)
        self.junkc = JunkCounter("serial", log)
        self.discarded_total = 0  # bytes thrown away right after opening (all opens)
        self.bench_sink = None    # set by the benchmark: callable(frame: bytes, t_rx: float)
        self.opens = 0            # +1 every time the port is (re)opened
        self.up = False
        self._ser = None
        self._loop = None
        self._stop = False
        self._bounce = False
        self._slip_errors_seen = 0
        self._wlock = threading.Lock()
        self._thread = None

    @property
    def junk(self):
        return self.junkc.total

    async def start(self):
        self._loop = asyncio.get_running_loop()
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop = True

    def _open(self):
        s = serial.Serial()
        s.port, s.baudrate, s.timeout, s.write_timeout = self.port, self.baud, 0.05, 1.0
        s.dtr = False  # keep the auto-reset lines quiet so opening the port does not reboot the board
        s.rts = False
        s.open()
        return s

    def bounce(self):
        """Benchmark fault 'disconnect': the reader thread closes the port and opens it again."""
        self._bounce = True

    def _discard_stale(self, ser):
        """Right after opening, throw away what the port already holds and what arrives in the next
        SETTLE_S seconds. Those bytes are old contents of the USB driver's buffer, not news from A
        (known issue in docs/operator_interface.md). Returns how many bytes were thrown away."""
        n = ser.in_waiting
        ser.reset_input_buffer()
        end = time.perf_counter() + self.SETTLE_S
        while time.perf_counter() < end:
            n += len(ser.read(max(1, ser.in_waiting)))
        return n

    def _reader(self):
        call = self._loop.call_soon_threadsafe
        while not self._stop:
            try:
                if self._ser is None:
                    ser = self._open()
                    dropped = self._discard_stale(ser)
                    self.discarded_total += dropped
                    self.decoder = SlipDecoder(max_len=512)   # never continue a frame from before
                    self._slip_errors_seen = 0
                    self._ser = ser
                    self.opens += 1
                    self.up = True
                    self.log.write("serial", "evt", event="port_open", port=self.port, discarded_bytes=dropped)
                if self._bounce:
                    self._bounce = False
                    with self._wlock:
                        self._ser.close()
                        self._ser = None
                    self.up = False
                    self.log.write("serial", "evt", event="port_closed", why="benchmark fault: disconnect")
                    call(self.on_down)
                    time.sleep(self.retry_s)
                    continue
                data = self._ser.read(1)        # returns as soon as one byte is there (or after 50 ms)
                if data:
                    t_rx = time.perf_counter()
                    waiting = self._ser.in_waiting
                    if waiting:
                        data += self._ser.read(waiting)
                    self._on_bytes(data, t_rx)
                self.junkc.flush()
            except (serial.SerialException, OSError, AttributeError) as e:
                if self.up:
                    self.up = False
                    self.log.write("serial", "evt", event="port_lost", err=str(e))
                    call(self.on_down)
                try:
                    if self._ser:
                        self._ser.close()
                except Exception:
                    pass
                self._ser = None
                time.sleep(self.retry_s)
        self.junkc.flush(force=True)

    def _on_bytes(self, data: bytes, t_rx: float):
        """Reader thread."""
        for frame in self.decoder.feed(data):
            if frame[:1] == b"{":
                self._loop.call_soon_threadsafe(self._on_json, frame)
            elif self.bench_sink is not None:
                self.bench_sink(frame, t_rx)
            else:
                self.junkc.add(frame, "not_json")
        if self.decoder.errors != self._slip_errors_seen:  # broken SLIP frames (bad escape, too long)
            for _ in range(self.decoder.errors - self._slip_errors_seen):
                self.junkc.add(b"", "bad_slip")
            self._slip_errors_seen = self.decoder.errors

    def _on_json(self, frame: bytes):
        """asyncio loop."""
        msg = _parse(frame)
        if msg is None:
            self.junkc.add(frame, "bad_json")
            return
        self.log.write("serial", "rx", msg=msg)
        self.on_message(msg)

    def write_raw(self, data: bytes) -> float:
        """Benchmark thread: write bytes now. Returns perf_counter() when the write has finished."""
        with self._wlock:
            ser = self._ser
            if not self.up or ser is None:
                raise ConnectionError("serial port not open")
            try:
                ser.write(data)
                ser.flush()
            except (serial.SerialException, OSError) as e:
                raise ConnectionError(str(e))
        return time.perf_counter()

    async def send(self, msg: dict):
        """Returns when the bytes have been written to the port (= 'delivery' on serial)."""
        if not self.up or self._ser is None:
            raise ConnectionError("serial port not open")
        raw = json.dumps(msg, separators=(",", ":")).encode()
        wire = slip_encode(raw)
        self.log.write("serial", "tx", msg=msg)
        try:
            await self._loop.run_in_executor(None, self.write_raw, wire)
        except (serial.SerialException, OSError) as e:
            raise ConnectionError(str(e))


class TcpLink:
    name = "tcp"
    HELLO_TIMEOUT_S = 3.0  # UNTESTED (encryption): B's hello must arrive this soon after connecting

    def __init__(self, host, port, log, on_message, on_down, on_up=None, retry_s=0.5, crypto_key=None):
        self.host, self.port, self.log = host, port, log
        self.crypto_key = crypto_key  # UNTESTED: 16-byte key = encrypted link; None = plaintext (master)
        self._sess = None
        self.retry_s = retry_s  # wait between reconnect attempts
        self.on_message, self.on_down, self.on_up = on_message, on_down, on_up
        self.junkc = JunkCounter("tcp", log)
        self.up = False
        self._w = None
        self._task = None
        self._stop = False

    @property
    def junk(self):
        return self.junkc.total

    async def start(self):
        self._task = asyncio.create_task(self._run())

    def stop(self):
        self._stop = True
        if self._task:
            self._task.cancel()
        if self._w:
            self._w.close()

    def drop(self, why: str):
        """Close the socket now (e.g. heartbeats stopped). The run loop will reconnect."""
        self.log.write("tcp", "evt", event="drop", why=why)
        if self._w:
            self._w.close()

    async def _run(self):
        while not self._stop:
            try:
                r, w = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), 3.0)
            except (OSError, asyncio.TimeoutError):
                await asyncio.sleep(self.retry_s)
                continue
            sock = w.get_extra_info("socket")
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # TCP_NODELAY on
            dec = LenFrameDecoder(max_len=512)
            frames = _frames(r, dec)
            sess = None
            try:
                if self.crypto_key is not None:  # UNTESTED: hello exchange before the link counts as up
                    sess = prodcrypt.Session(self.crypto_key, me=b"G", peer=b"B")
                    w.write(lenframe_encode(sess.hello()))
                    await w.drain()
                    async with asyncio.timeout(self.HELLO_TIMEOUT_S):
                        first = await anext(frames)
                    sess.take_hello(first)
                    self.log.write("tcp", "evt", event="encrypted_session_up")
                self._sess = sess
                self._w = w
                self.up = True
                self.log.write("tcp", "evt", event="connected", peer=f"{self.host}:{self.port}",
                               encrypted=sess is not None)
                if self.on_up:
                    self.on_up()
                async for frame in frames:
                    if sess is not None:
                        frame = sess.open(frame)  # CryptoError -> close and reconnect
                    msg = _parse(frame)
                    if msg is None:
                        self.junkc.add(frame, "bad_json")
                        continue
                    self.log.write("tcp", "rx", msg=msg)
                    self.on_message(msg)
            except _BadLength:  # stream out of sync: close and reconnect
                self.log.write("tcp", "evt", event="bad_length")
            except prodcrypt.CryptoError as e:  # UNTESTED: never trust the connection after this
                self.log.write("tcp", "evt", event="crypto_fail", why=str(e))
                self.log.say(f"B link: encryption check failed ({e}): reconnecting")
            except (TimeoutError, StopAsyncIteration):  # UNTESTED: no hello from B (TimeoutError is an OSError too)
                if sess is not None and not sess.ready:
                    self.log.write("tcp", "evt", event="crypto_fail", why="no hello from B (is PROD_ENCRYPT on in B?)")
            except (OSError, asyncio.IncompleteReadError):
                pass
            finally:
                await frames.aclose()
                self._sess = None
                self.up = False
                self.junkc.flush(force=True)
                w.close()
                self.log.write("tcp", "evt", event="disconnected")
                self.on_down()
            await asyncio.sleep(self.retry_s)

    async def send(self, msg: dict):
        """Returns when the bytes are handed to the TCP socket and flushed (= 'delivery' on TCP)."""
        if not self.up or self._w is None:
            raise ConnectionError("tcp not connected")
        raw = json.dumps(msg, separators=(",", ":")).encode()
        self.log.write("tcp", "tx", msg=msg)
        if self._sess is not None:  # UNTESTED: seal + write with no await between, so seq order = wire order
            try:
                raw = self._sess.seal(raw)
            except prodcrypt.CryptoError as e:
                raise ConnectionError(str(e))
        try:
            self._w.write(lenframe_encode(raw))
            await self._w.drain()
        except (OSError, ConnectionError) as e:
            raise ConnectionError(str(e))
