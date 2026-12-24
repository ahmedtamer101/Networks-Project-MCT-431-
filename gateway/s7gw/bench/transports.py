"""One class per protocol. A transport only moves ATR records to the device and back; timing,
checking and counting are done by the runner (runner.py), the same way for every protocol.

All of them run in the benchmark thread with blocking calls, so an answer is time-stamped the
moment it arrives (no asyncio scheduling delay inside the measured time):
  serial      USB serial to A (SLIP), through the gateway's SerialLink reader thread
  tcp         B:5001, 2-byte length prefix, TCP_NODELAY
  udp         B:5002, one datagram per record
  mqtt_qos0/1 via the Mosquitto broker on this PC; B answers on the response topic. The paho network
              loop is driven by this thread (no paho thread): the RTT ends when the ANSWER from B's
              application arrives, never at the broker's PUBACK (PUBACK is recorded as 'delivery').
  modbus      B:502, the register block of docs/messages.md section 10 (write, then poll)."""
import os
import queue
import socket
import time
from collections import deque

from s7proto import LenFrameDecoder, crc16_ccitt, lenframe_encode, slip_encode

from .timing import now, sleep_until

PROTOCOLS = ("serial", "tcp", "udp", "mqtt_qos0", "mqtt_qos1", "modbus")


class Transport:
    name = "?"

    def open(self):
        raise NotImplementedError

    def close(self):
        pass

    def info(self) -> dict:
        """Conditions to record with each run."""
        return {}

    def reconnect(self, timeout_s=30.0, stop=None):
        """Close, then open again until it works. Raises ConnectionError after timeout_s."""
        self.close()
        end = now() + timeout_s
        last = None
        while now() < end and not (stop and stop.is_set()):
            try:
                self.open()
                return
            except (OSError, ConnectionError) as e:
                last = e
                time.sleep(0.05)
        raise ConnectionError(f"{self.name}: could not reconnect within {timeout_s:.0f} s ({last})")

    def exchange(self, frame, copies, deadline_s, on_frame) -> dict:
        """Send `frame` `copies` times (0 = omit, 2 = duplicate), then hand every answer to
        on_frame(frame, t_rx) until it returns True or the deadline passes."""
        raise NotImplementedError

    def drain(self, seconds, on_frame):
        """After the last request: collect late or duplicate answers for a short time."""


class StreamTransport(Transport):
    """Shared exchange() for the protocols where answers simply arrive (all but Modbus)."""

    def send(self, frame):
        """Returns a handle for delivered_at()."""
        raise NotImplementedError

    def delivered_at(self, handle):
        return handle

    def recv(self, timeout):
        """One answer (frame, t_rx) or None after `timeout` seconds."""
        raise NotImplementedError

    def exchange(self, frame, copies, deadline_s, on_frame):
        t_send = now()
        handles = []
        try:
            for _ in range(copies):
                handles.append(self.send(frame))
        except (OSError, ConnectionError) as e:
            return {"t_send": t_send, "t_delivery": None, "transactions": None, "error": f"send failed: {e}"}
        deadline = t_send + deadline_s
        err = None
        try:
            while True:
                rem = deadline - now()
                if rem <= 0:
                    break
                got = self.recv(rem)
                if got is not None and on_frame(*got):
                    break
        except (OSError, ConnectionError) as e:
            err = f"receive failed: {e}"
        t_del = self.delivered_at(handles[0]) if handles and err is None else None
        return {"t_send": t_send, "t_delivery": t_del, "transactions": None, "error": err}

    def drain(self, seconds, on_frame):
        end = now() + seconds
        try:
            while (rem := end - now()) > 0:
                got = self.recv(rem)
                if got is not None:
                    on_frame(*got)
        except (OSError, ConnectionError):
            pass


# ------------------------------------------------------------------ USB serial (A)
class SerialTransport(StreamTransport):
    name = "serial"

    def __init__(self, link):
        self.link = link
        self.q = queue.Queue()

    def info(self):
        return {"serial_port": self.link.port, "serial_baud": self.link.baud}

    def open(self, timeout_s=5.0):
        end = now() + timeout_s
        while not self.link.up:
            if now() > end:
                raise ConnectionError("serial port to A is not open")
            time.sleep(0.01)
        self.link.bench_sink = self._sink

    def _sink(self, frame, t_rx):  # SerialLink reader thread
        self.q.put((frame, t_rx))

    def close(self):
        self.link.bench_sink = None

    def reconnect(self, timeout_s=30.0, stop=None):
        """'disconnect' fault: the gateway closes COM port and opens it again (reader thread)."""
        opens = self.link.opens
        self.link.bounce()
        end = now() + timeout_s
        while not (self.link.opens > opens and self.link.up):
            if now() > end or (stop and stop.is_set()):
                raise ConnectionError("serial: port did not reopen")
            time.sleep(0.002)
        self.link.bench_sink = self._sink

    def send(self, frame):
        return self.link.write_raw(slip_encode(frame))  # time the write finished = delivery

    def recv(self, timeout):
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None


# ------------------------------------------------------------------ TCP (B:5001)
class TcpTransport(StreamTransport):
    name = "tcp"

    def __init__(self, ip, port=5001):
        self.ip, self.port = ip, port
        self.sock = None
        self.pending = deque()

    def info(self):
        return {"b_ip": self.ip, "port": self.port}

    def open(self):
        s = socket.create_connection((self.ip, self.port), timeout=3.0)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # TCP_NODELAY on
        self.sock, self.dec, self.pending = s, LenFrameDecoder(max_len=512), deque()

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def send(self, frame):
        if self.sock is None:
            raise ConnectionError("not connected")
        self.sock.sendall(lenframe_encode(frame))
        return now()

    def recv(self, timeout):
        if self.pending:
            return self.pending.popleft()
        if self.sock is None:
            raise ConnectionError("not connected")
        self.sock.settimeout(max(timeout, 1e-4))
        try:
            data = self.sock.recv(4096)
        except socket.timeout:
            return None
        t_rx = now()
        if not data:
            raise ConnectionError("connection closed by B")
        for f in self.dec.feed(data):
            self.pending.append((f, t_rx))
        if self.dec.error:
            raise ConnectionError("bad length prefix (stream out of sync)")
        return self.pending.popleft() if self.pending else None


# ------------------------------------------------------------------ UDP (B:5002)
class UdpTransport(StreamTransport):
    name = "udp"

    def __init__(self, ip, port=5002):
        self.ip, self.port = ip, port
        self.sock = None

    def info(self):
        return {"b_ip": self.ip, "port": self.port}

    def open(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((self.ip, self.port))  # fixes the peer: only B's datagrams are received
        self.sock = s

    def close(self):
        if self.sock:
            self.sock.close()
            self.sock = None

    def send(self, frame):
        if self.sock is None:
            raise ConnectionError("not open")
        self.sock.send(frame)
        return now()

    def recv(self, timeout):
        if self.sock is None:
            raise ConnectionError("not open")
        self.sock.settimeout(max(timeout, 1e-4))
        try:
            data = self.sock.recv(2048)
        except socket.timeout:
            return None
        except ConnectionResetError:  # Windows reports an earlier ICMP "port unreachable" this way
            return None
        return (data, now())


# ------------------------------------------------------------------ MQTT (via the broker)
class MqttTransport(StreamTransport):
    def __init__(self, host, port, user, password, qos):
        self.host, self.port, self.user, self.password, self.qos = host, port, user, password, qos
        self.name = f"mqtt_qos{qos}"
        self.req_topic = f"s7/bench/b/req/q{qos}"
        self.resp_topic = f"s7/bench/b/resp/q{qos}"
        self.c = None
        self.q = deque()
        self._pub_t = {}

    def info(self):
        return {"mqtt_broker": f"{self.host}:{self.port}", "qos": self.qos,
                "req_topic": self.req_topic, "resp_topic": self.resp_topic}

    def open(self, timeout_s=5.0):
        import paho.mqtt.client as mqtt
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"s7-bench-{os.getpid()}",
                        protocol=mqtt.MQTTv311, clean_session=True)
        c.username_pw_set(self.user, self.password)
        state = {"conn": None, "suback": None}

        def on_connect(cl, ud, flags, rc, props=None):
            state["conn"] = (not rc.is_failure, str(rc))

        def on_subscribe(cl, ud, mid, rcs, props=None):
            state["suback"] = [getattr(r, "value", r) for r in rcs]

        def on_message(cl, ud, m):
            self.q.append((bytes(m.payload), now()))   # the answer from B's application

        def on_publish(cl, ud, mid, rc=None, props=None):
            self._pub_t[mid] = now()                    # QoS 1: broker's PUBACK; QoS 0: written to socket

        c.on_connect, c.on_subscribe, c.on_message, c.on_publish = on_connect, on_subscribe, on_message, on_publish
        c.connect(self.host, self.port, keepalive=30)
        c.socket().setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # TCP_NODELAY on
        self.c, self.q, self._pub_t = c, deque(), {}
        end = now() + timeout_s
        while state["conn"] is None:
            self._loop(0.05)
            if now() > end:
                raise ConnectionError("no CONNACK from the broker")
        if not state["conn"][0]:
            raise ConnectionError(f"broker refused the login: {state['conn'][1]}")
        c.subscribe(self.resp_topic, qos=self.qos)
        while state["suback"] is None:
            self._loop(0.05)
            if now() > end:
                raise ConnectionError("no SUBACK from the broker")
        if state["suback"][0] not in (0, 1, 2):
            raise ConnectionError(f"subscribe refused (code {state['suback'][0]}); check mosquitto/acl")

    def _loop(self, timeout):
        rc = self.c.loop(timeout=timeout)
        if rc != 0:
            raise ConnectionError(f"MQTT connection lost (paho rc={rc})")

    def close(self):
        if self.c:
            try:
                self.c.disconnect()
                self.c.loop(0.01)
            except Exception:
                pass
            try:
                s = self.c.socket()
                if s:
                    s.close()
            except Exception:
                pass
            self.c = None

    def send(self, frame):
        if self.c is None:
            raise ConnectionError("not connected")
        info = self.c.publish(self.req_topic, frame, qos=self.qos)
        if info.rc != 0:
            raise ConnectionError(f"publish failed (paho rc={info.rc})")
        return info.mid

    def delivered_at(self, mid):
        end = now() + 0.2  # QoS 1: the PUBACK may come after B's answer; wait a little for it
        while mid not in self._pub_t and now() < end:
            self._loop(0.01)
        return self._pub_t.pop(mid, None)

    def recv(self, timeout):
        if self.q:
            return self.q.popleft()
        if self.c is None:
            raise ConnectionError("not connected")
        end = now() + timeout
        while (rem := end - now()) > 0:
            self._loop(min(rem, 0.1))
            if self.q:
                if self.c.want_write():   # QoS 1: send our PUBACK for B's answer now, not at the next loop
                    self.c.loop_write()
                return self.q.popleft()
        return None


# ------------------------------------------------------------------ Modbus TCP (B:502)
def bytes_to_regs(b: bytes):
    if len(b) % 2:
        b += b"\x00"
    return [(b[i] << 8) | b[i + 1] for i in range(0, len(b), 2)]


def regs_to_bytes(regs):
    return b"".join(bytes(((r >> 8) & 0xFF, r & 0xFF)) for r in regs)


class ModbusTransport(Transport):
    """docs/messages.md section 10, REQ_TYPE 4 (BENCH):
    1. FC16 write of holding registers 0..(16 + data) with a NEW REQ_SEQ  -> 'delivery' (not completion)
    2. FC4 read of input registers 0..(16 + data), repeated every poll_s, until DONE_SEQ == REQ_SEQ,
       ACK_SEQ == REQ_SEQ and RES_CRC is right -> the response bytes are in RESP_DATA.
    Old register contents (an earlier REQ_SEQ) are stale and never accepted. Every write and every read
    is one Modbus transaction; the count is recorded per message."""
    name = "modbus"
    UNIT = 1

    def __init__(self, ip, port=502, poll_s=0.010):
        self.ip, self.port, self.poll_s = ip, port, poll_s
        self.c = None
        self.seq = 0

    def info(self):
        return {"b_ip": self.ip, "port": self.port, "modbus_poll_ms": self.poll_s * 1000}

    def open(self):
        from pymodbus.client import ModbusTcpClient

        class PlainTcpClient(ModbusTcpClient):
            # pymodbus 3.17's "sync" TCP client normally runs an async client on a hidden thread, which
            # would add a thread hand-off to every measured transaction and hides the socket (no
            # TCP_NODELAY). This switches it to pymodbus's own plain-socket code path.
            _run_async = False

        c = PlainTcpClient(self.ip, port=self.port, timeout=1.0, retries=0)
        if not c.connect():
            raise ConnectionError(f"Modbus connect to {self.ip}:{self.port} failed")
        c.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # TCP_NODELAY on
        self.c = c
        r = self._read(4)
        # Start after the last REQ_SEQ that B has seen, so a new request can never be mistaken
        # for an old one (B would treat the same REQ_SEQ as a duplicate and keep its old answer).
        self.seq = max(r[0], r[3])

    def close(self):
        if self.c:
            try:
                self.c.close()
            finally:
                self.c = None

    def _read(self, count):
        from pymodbus.exceptions import ModbusException
        if self.c is None:
            raise ConnectionError("not connected")
        try:
            rr = self.c.read_input_registers(0, count=count, device_id=self.UNIT)
        except ModbusException as e:
            raise ConnectionError(f"read failed: {e}")
        if rr.isError():
            raise ConnectionError(f"read returned an error: {rr}")
        return rr.registers

    def _write(self, regs):
        from pymodbus.exceptions import ModbusException
        if self.c is None:
            raise ConnectionError("not connected")
        try:
            rr = self.c.write_registers(0, regs, device_id=self.UNIT)
        except ModbusException as e:
            raise ConnectionError(f"write failed: {e}")
        if rr.isError():
            raise ConnectionError(f"write returned an error: {rr}")

    @staticmethod
    def status_crc_ok(r):
        return crc16_ccitt(regs_to_bytes(r[0:9])) == r[9]

    def exchange(self, frame, copies, deadline_s, on_frame):
        self.seq = self.seq % 65535 + 1  # REQ_SEQ 1..65535, a new one for every request
        seq = self.seq
        head = [4, 0, 0, 0, 0, 0, 0]  # REQ_TYPE=4 BENCH, JOB_ID/PART_ID/ARG1/ARG2 = 0
        block = [seq] + head + [crc16_ccitt(regs_to_bytes(head))] + [0] * 7 + [len(frame)] + bytes_to_regs(frame)
        n_read = 17 + max(len(bytes_to_regs(frame)), 5)  # enough for an echo or a 9-byte NAK
        t_send = now()
        deadline = t_send + deadline_s
        res = {"t_send": t_send, "t_delivery": None, "transactions": 0, "error": None}
        try:
            for i in range(copies):
                self._write(block)
                res["transactions"] += 1
                if i == 0:
                    res["t_delivery"] = now()  # FC16 success = DELIVERY only
            if copies == 0:  # omitted: nothing was sent, just wait out the deadline
                sleep_until(deadline)
                return res
            while True:
                r = self._read(n_read)
                t = now()
                res["transactions"] += 1
                if r[0] == seq and self.status_crc_ok(r):  # B has looked at THIS request
                    if r[1] == 2:  # acceptance: rejected
                        res["rejected"] = f"B rejected the block, REJECT_REASON={r[2]}"
                        return res
                    if r[3] == seq:  # completion of THIS request
                        n = r[16]
                        data = regs_to_bytes(r[17:17 + (n + 1) // 2])[:n]
                        if on_frame(data, t):
                            return res
                if t >= deadline:
                    return res
                sleep_until(min(t + self.poll_s, deadline))
        except ConnectionError as e:
            res["error"] = str(e)
            return res
