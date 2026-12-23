"""The two physical links. Each one turns bytes into JSON dicts and back.
  SerialLink: USB serial to station A, SLIP framing.
  TcpLink:    Wi-Fi TCP to station B, 2-byte length framing, TCP_NODELAY on.
Both call  on_message(dict)  for every good JSON message and  on_down()  when the link is lost."""
import asyncio
import json
import socket
import threading

import serial

from s7proto import SlipDecoder, LenFrameDecoder, slip_encode, lenframe_encode


def _parse(link, raw: bytes):
    """bytes -> dict, or None (and log it as junk). Junk is counted, never trusted."""
    try:
        msg = json.loads(raw.decode("utf-8"))
        if not isinstance(msg, dict):
            raise ValueError("not an object")
        return msg
    except Exception:
        link.junk += 1
        link.log.write(link.name, "junk", hex=raw[:64].hex())
        return None


class SerialLink:
    name = "serial"

    def __init__(self, port, baud, log, on_message, on_down, retry_s=0.25):
        self.port, self.baud, self.log = port, baud, log
        self.retry_s = retry_s  # how often to try to reopen a lost port
        self.on_message, self.on_down = on_message, on_down
        self.decoder = SlipDecoder(max_len=512)
        self.junk = 0
        self.up = False
        self._ser = None
        self._loop = None
        self._stop = False
        self._thread = None

    async def start(self):
        self._loop = asyncio.get_running_loop()
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop = True

    def _open(self):
        s = serial.Serial()
        s.port, s.baudrate, s.timeout, s.write_timeout = self.port, self.baud, 0.02, 1.0
        s.dtr = False  # keep the auto-reset lines quiet so opening the port does not reboot the board
        s.rts = False
        s.open()
        return s

    def _reader(self):
        import time
        while not self._stop:
            try:
                if self._ser is None:
                    self._ser = self._open()
                    self.up = True
                    self._loop.call_soon_threadsafe(lambda: self.log.write("serial", "evt", event="port_open", port=self.port))
                data = self._ser.read(256)
                if data:
                    self._loop.call_soon_threadsafe(self._on_bytes, data)
            except (serial.SerialException, OSError) as e:
                if self.up:
                    self.up = False
                    self._loop.call_soon_threadsafe(lambda err=str(e): self.log.write("serial", "evt", event="port_lost", err=err))
                    self._loop.call_soon_threadsafe(self.on_down)
                try:
                    if self._ser:
                        self._ser.close()
                except Exception:
                    pass
                self._ser = None
                time.sleep(self.retry_s)

    def _on_bytes(self, data: bytes):
        for frame in self.decoder.feed(data):
            msg = _parse(self, frame)
            if msg is not None:
                self.log.write("serial", "rx", msg=msg)
                self.on_message(msg)

    async def send(self, msg: dict):
        """Returns when the bytes have been written to the port (= 'delivery' on serial)."""
        if not self.up or self._ser is None:
            raise ConnectionError("serial port not open")
        raw = json.dumps(msg, separators=(",", ":")).encode()
        wire = slip_encode(raw)
        self.log.write("serial", "tx", msg=msg)

        def _w():
            self._ser.write(wire)
            self._ser.flush()
        try:
            await self._loop.run_in_executor(None, _w)
        except (serial.SerialException, OSError) as e:
            raise ConnectionError(str(e))


class TcpLink:
    name = "tcp"

    def __init__(self, host, port, log, on_message, on_down, on_up=None, retry_s=0.5):
        self.host, self.port, self.log = host, port, log
        self.retry_s = retry_s  # wait between reconnect attempts
        self.on_message, self.on_down, self.on_up = on_message, on_down, on_up
        self.junk = 0
        self.up = False
        self._w = None
        self._task = None
        self._stop = False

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
            self._w = w
            self.up = True
            self.log.write("tcp", "evt", event="connected", peer=f"{self.host}:{self.port}")
            if self.on_up:
                self.on_up()
            dec = LenFrameDecoder(max_len=512)
            try:
                while True:
                    data = await r.read(1024)
                    if not data:
                        break
                    for frame in dec.feed(data):
                        msg = _parse(self, frame)
                        if msg is not None:
                            self.log.write("tcp", "rx", msg=msg)
                            self.on_message(msg)
                    if dec.error:  # stream out of sync: close and reconnect
                        self.log.write("tcp", "evt", event="bad_length")
                        break
            except (OSError, asyncio.IncompleteReadError):
                pass
            finally:
                self.up = False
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
        try:
            self._w.write(lenframe_encode(raw))
            await self._w.drain()
        except (OSError, ConnectionError) as e:
            raise ConnectionError(str(e))
