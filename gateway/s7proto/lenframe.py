"""TCP framing: 2-byte big-endian length, then that many bytes (length excludes the prefix).
Length must be 1..max_len. A bad length means the stream is out of sync: close the connection."""
import struct


def lenframe_encode(data: bytes) -> bytes:
    if not 1 <= len(data) <= 65535:
        raise ValueError("message length must be 1..65535")
    return struct.pack(">H", len(data)) + data


class LenFrameDecoder:
    def __init__(self, max_len: int = 512):
        self.max_len = max_len
        self.error = False  # set when a bad length is seen; decoding then stops
        self._buf = bytearray()

    def feed(self, data: bytes) -> list:
        frames = []
        if self.error:
            return frames
        self._buf += data
        while len(self._buf) >= 2:
            want = (self._buf[0] << 8) | self._buf[1]
            if want == 0 or want > self.max_len:
                self.error = True
                self._buf.clear()
                break
            if len(self._buf) < 2 + want:
                break
            frames.append(bytes(self._buf[2:2 + want]))
            del self._buf[:2 + want]
        return frames
