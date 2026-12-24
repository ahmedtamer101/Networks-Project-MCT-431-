"""Unit tests for the Python protocol code (no C++ needed)."""
import struct
import unittest

from s7proto import (AtrStatus, LenFrameDecoder, SlipDecoder, atr_check, atr_encode,
                     atr_nak_decode, atr_nak_encode, atr_respond, crc16_ccitt, lenframe_encode,
                     make_payload, slip_encode)


def crc_bitwise(data: bytes) -> int:
    """Independent slow reference implementation (different algorithm from the table one)."""
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


class CrcTests(unittest.TestCase):
    def test_check_value(self):
        self.assertEqual(crc16_ccitt(b"123456789"), 0x29B1)

    def test_empty_is_init(self):
        self.assertEqual(crc16_ccitt(b""), 0xFFFF)

    def test_matches_bitwise_reference(self):
        for n in (1, 7, 64, 138, 255):
            data = bytes((i * 31 + 7) & 0xFF for i in range(n))
            self.assertEqual(crc16_ccitt(data), crc_bitwise(data))

    def test_running_crc(self):
        a, b = b"1234", b"56789"
        self.assertEqual(crc16_ccitt(b, crc16_ccitt(a)), 0x29B1)

    def test_crc_appended_gives_zero(self):
        data = b"hello"
        self.assertEqual(crc16_ccitt(data + struct.pack(">H", crc16_ccitt(data))), 0)


class AtrTests(unittest.TestCase):
    def test_layout_big_endian(self):
        f = atr_encode(0x0102, 0x0A0B0C0D, 16)
        self.assertEqual(len(f), 26)
        self.assertEqual(f[:8], bytes.fromhex("0102 0A0B0C0D 0010".replace(" ", "")))
        self.assertEqual(f[8:24], bytes((0x0A0B0C0D + i) & 0xFF for i in range(16)))
        self.assertEqual(struct.unpack(">H", f[24:])[0], crc16_ccitt(f[:24]))

    def test_payload_wraps_mod_256(self):
        self.assertEqual(make_payload(250, 8), bytes([250, 251, 252, 253, 254, 255, 0, 1]))

    def test_all_sizes_ok(self):
        for n in (16, 64, 128):
            f = atr_encode(7, 0, n)
            self.assertEqual(len(f), 10 + n)
            self.assertEqual(atr_check(f).status, AtrStatus.OK)

    def test_seq_max(self):
        f = atr_encode(1, 0xFFFFFFFF, 64)
        i = atr_check(f)
        self.assertEqual((i.status, i.seq), (AtrStatus.OK, 0xFFFFFFFF))

    def test_bad_payload_len_rejected_on_encode(self):
        with self.assertRaises(ValueError):
            atr_encode(1, 0, 17)

    def test_corrupt_after_crc(self):
        f = bytearray(atr_encode(1, 5, 64))
        f[20] ^= 0x01
        self.assertEqual(atr_check(bytes(f)).status, AtrStatus.BAD_CRC)

    def test_bad_payload_with_good_crc(self):
        f = bytearray(atr_encode(1, 5, 16))
        f[10] ^= 0xFF
        f[-2:] = struct.pack(">H", crc16_ccitt(bytes(f[:-2])))  # sender recomputed CRC
        self.assertEqual(atr_check(bytes(f)).status, AtrStatus.BAD_PAYLOAD)

    def test_length_problems(self):
        f = atr_encode(1, 5, 16)
        self.assertEqual(atr_check(f[:5]).status, AtrStatus.TOO_SHORT)
        self.assertEqual(atr_check(f[:-1]).status, AtrStatus.BAD_LENGTH)
        self.assertEqual(atr_check(f + b"\x00").status, AtrStatus.BAD_LENGTH)

    def test_nak_roundtrip(self):
        n = atr_nak_encode(9, 1234, AtrStatus.BAD_CRC)
        self.assertEqual(len(n), 9)
        i = atr_nak_decode(n)
        self.assertEqual((i.status, i.test_id, i.seq), (AtrStatus.BAD_CRC, 9, 1234))
        bad = bytearray(n)
        bad[3] ^= 1
        self.assertIsNone(atr_nak_decode(bytes(bad)))

    def test_respond_echo_or_nak(self):
        good = atr_encode(3, 77, 64)
        self.assertEqual(atr_respond(good), good)              # good record: echoed unchanged
        bad = bytearray(good)
        bad[20] ^= 0x01                                         # corrupted after the CRC
        i = atr_nak_decode(atr_respond(bytes(bad)))
        self.assertEqual((i.status, i.test_id, i.seq), (AtrStatus.BAD_CRC, 3, 77))
        self.assertEqual(atr_nak_decode(atr_respond(b"\x01")).status, AtrStatus.TOO_SHORT)


class SlipTests(unittest.TestCase):
    def test_known_vector(self):
        self.assertEqual(slip_encode(bytes([0x01, 0xC0, 0xDB, 0x02])),
                         bytes([0xC0, 0x01, 0xDB, 0xDC, 0xDB, 0xDD, 0x02, 0xC0]))

    def test_roundtrip_all_byte_values(self):
        data = bytes(range(256))
        d = SlipDecoder()
        self.assertEqual(d.feed(slip_encode(data)), [data])

    def test_two_frames_and_split_feed(self):
        wire = slip_encode(b"abc") + slip_encode(b"\xc0")
        d = SlipDecoder()
        got = []
        for b in wire:  # one byte at a time
            got += d.feed(bytes([b]))
        self.assertEqual(got, [b"abc", b"\xc0"])

    def test_empty_frames_ignored(self):
        self.assertEqual(SlipDecoder().feed(b"\xc0\xc0\xc0"), [])

    def test_bad_escape_dropped_and_counted(self):
        d = SlipDecoder()
        got = d.feed(b"\xc0\x01\xdb\x99\x02\xc0" + slip_encode(b"ok"))
        self.assertEqual(got, [b"ok"])
        self.assertEqual(d.errors, 1)

    def test_too_long_dropped(self):
        d = SlipDecoder(max_len=4)
        self.assertEqual(d.feed(slip_encode(b"12345") + slip_encode(b"1234")), [b"1234"])
        self.assertEqual(d.errors, 1)


class LenFrameTests(unittest.TestCase):
    def test_known_vector(self):
        self.assertEqual(lenframe_encode(b"\xaa\xbb\xcc"), bytes.fromhex("0003aabbcc"))

    def test_roundtrip_split_and_joined(self):
        wire = lenframe_encode(b"hello") + lenframe_encode(b"x" * 300)
        d = LenFrameDecoder(max_len=512)
        got = d.feed(wire[:4]) + d.feed(wire[4:])
        self.assertEqual(got, [b"hello", b"x" * 300])

    def test_zero_or_too_big_is_error(self):
        for wire in (b"\x00\x00abc", b"\x02\x01abc"):
            d = LenFrameDecoder(max_len=512)
            self.assertEqual(d.feed(wire), [])
            self.assertTrue(d.error)

    def test_encode_rejects_empty(self):
        with self.assertRaises(ValueError):
            lenframe_encode(b"")


if __name__ == "__main__":
    unittest.main()
