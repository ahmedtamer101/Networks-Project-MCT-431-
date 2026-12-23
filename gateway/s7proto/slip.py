"""SLIP framing (RFC 1055) for the USB serial link.
Wire frame: END + escaped(data) + END.  0xC0 -> 0xDB 0xDC,  0xDB -> 0xDB 0xDD."""

END, ESC, ESC_END, ESC_ESC = 0xC0, 0xDB, 0xDC, 0xDD


def slip_encode(data: bytes) -> bytes:
    out = bytearray([END])
    for b in data:
        if b == END:
            out += bytes((ESC, ESC_END))
        elif b == ESC:
            out += bytes((ESC, ESC_ESC))
        else:
            out.append(b)
    out.append(END)
    return bytes(out)


class SlipDecoder:
    """Feed received bytes; get complete frames back. Bad frames (bad escape or
    longer than max_len) are dropped and counted in .errors. Empty frames are ignored."""

    def __init__(self, max_len: int = 512):
        self.max_len = max_len
        self.errors = 0
        self._buf = bytearray()
        self._esc = False
        self._bad = False

    def feed(self, data: bytes) -> list:
        frames = []
        for b in data:
            if b == END:
                if self._esc or self._bad:
                    self.errors += 1
                elif self._buf:
                    frames.append(bytes(self._buf))
                self._buf.clear()
                self._esc = False
                self._bad = False
                continue
            if self._bad:
                continue
            if self._esc:
                self._esc = False
                if b == ESC_END:
                    b = END
                elif b == ESC_ESC:
                    b = ESC
                else:
                    self._bad = True
                    continue
            elif b == ESC:
                self._esc = True
                continue
            if len(self._buf) >= self.max_len:
                self._bad = True
                continue
            self._buf.append(b)
        return frames
