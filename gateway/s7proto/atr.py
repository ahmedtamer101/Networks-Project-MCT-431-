"""Application Test Record (ATR), big-endian:
    test_id(2) seq(4) payload_len(2) payload(payload_len) crc16(2)
payload[i] = (seq + i) mod 256. crc16 covers header + payload. payload_len is 16, 64 or 128.
NAK (receiver found a bad record): test_id(2) seq(4) status(1) crc16(2), crc over first 7 bytes.
"""
import struct
from dataclasses import dataclass
from enum import IntEnum

from .crc16 import crc16_ccitt

HEADER_LEN = 8
CRC_LEN = 2
VALID_PAYLOAD_LENS = (16, 64, 128)
NAK_LEN = 9


class AtrStatus(IntEnum):
    OK = 0
    TOO_SHORT = 1    # fewer than 10 bytes
    BAD_LENGTH = 2   # payload_len not 16/64/128, or frame size does not match it
    BAD_CRC = 3
    BAD_PAYLOAD = 4  # CRC fine but payload != regenerated payload


@dataclass(frozen=True)
class AtrInfo:
    status: AtrStatus
    test_id: int      # parsed whenever len >= 8, else 0
    seq: int          # parsed whenever len >= 8, else 0
    payload_len: int  # parsed whenever len >= 8, else 0


def make_payload(seq: int, payload_len: int) -> bytes:
    return bytes((seq + i) & 0xFF for i in range(payload_len))


def atr_encode(test_id: int, seq: int, payload_len: int) -> bytes:
    if payload_len not in VALID_PAYLOAD_LENS:
        raise ValueError(f"payload_len must be one of {VALID_PAYLOAD_LENS}")
    body = struct.pack(">HIH", test_id, seq, payload_len) + make_payload(seq, payload_len)
    return body + struct.pack(">H", crc16_ccitt(body))


def atr_check(frame: bytes) -> AtrInfo:
    """Validate: length, then CRC, then payload regenerated from seq."""
    test_id = seq = plen = 0
    if len(frame) >= HEADER_LEN:
        test_id, seq, plen = struct.unpack(">HIH", frame[:HEADER_LEN])
    if len(frame) < HEADER_LEN + CRC_LEN:
        return AtrInfo(AtrStatus.TOO_SHORT, test_id, seq, plen)
    if plen not in VALID_PAYLOAD_LENS or len(frame) != HEADER_LEN + plen + CRC_LEN:
        return AtrInfo(AtrStatus.BAD_LENGTH, test_id, seq, plen)
    body = frame[:HEADER_LEN + plen]
    if crc16_ccitt(body) != struct.unpack(">H", frame[HEADER_LEN + plen:])[0]:
        return AtrInfo(AtrStatus.BAD_CRC, test_id, seq, plen)
    if body[HEADER_LEN:] != make_payload(seq, plen):
        return AtrInfo(AtrStatus.BAD_PAYLOAD, test_id, seq, plen)
    return AtrInfo(AtrStatus.OK, test_id, seq, plen)


def atr_nak_encode(test_id: int, seq: int, status: int) -> bytes:
    body = struct.pack(">HIB", test_id, seq, int(status))
    return body + struct.pack(">H", crc16_ccitt(body))


def atr_nak_decode(frame: bytes):
    """Returns AtrInfo (status = what the peer reported) or None if not a valid NAK."""
    if len(frame) != NAK_LEN:
        return None
    test_id, seq, status, crc = struct.unpack(">HIBH", frame)
    if crc16_ccitt(frame[:7]) != crc or not (1 <= status <= 4):
        return None
    return AtrInfo(AtrStatus(status), test_id, seq, 0)


def atr_respond(frame: bytes) -> bytes:
    """Benchmark responder (same as the C++ on ESP32 A and B): a good record is echoed back
    unchanged; anything else gets a 9-byte NAK carrying the status."""
    info = atr_check(frame)
    if info.status != AtrStatus.OK:
        return atr_nak_encode(info.test_id, info.seq, info.status)
    return bytes(frame)
