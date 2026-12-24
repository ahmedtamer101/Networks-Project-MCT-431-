"""Differential test: compile the C++ code with g++ and check it gives the SAME bytes
as the Python code, for many inputs. Skipped (not passed) if g++ is missing."""
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from s7proto import (SlipDecoder, LenFrameDecoder, atr_check, atr_encode, atr_nak_decode,
                     atr_nak_encode, atr_respond, crc16_ccitt, lenframe_encode, slip_encode)

CPP_DIR = Path(__file__).resolve().parents[2] / "firmware" / "lib" / "s7proto"
SOURCES = [CPP_DIR / "test" / "s7_cli.cpp"] + [CPP_DIR / "src" / f for f in
           ("crc16.cpp", "atr.cpp", "slip.cpp", "lenframe.cpp")]
EXE = None
_tmp = None


def h(b: bytes) -> str:
    return b.hex() if b else "-"


def cli(*args) -> str:
    r = subprocess.run([str(EXE), *map(str, args)], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, (args, r.stdout, r.stderr)
    return r.stdout


def setUpModule():
    global EXE, _tmp
    gpp = shutil.which("g++")
    if not gpp:
        raise unittest.SkipTest("g++ not found - C++ parity tests skipped")
    _tmp = tempfile.TemporaryDirectory()
    EXE = Path(_tmp.name) / "s7_cli.exe"
    subprocess.run([gpp, "-std=c++11", "-Wall", "-Wextra", "-Werror", "-o", str(EXE),
                    *map(str, SOURCES)], check=True)


def tearDownModule():
    if _tmp:
        _tmp.cleanup()


def random_blobs(rng, count, max_len):
    return [bytes(rng.randrange(256) for _ in range(rng.randrange(1, max_len + 1)))
            for _ in range(count)]


class CppParity(unittest.TestCase):
    def test_cpp_selftest(self):
        self.assertEqual(cli("selftest").strip(), "SELFTEST OK")

    def test_crc_check_value_in_cpp(self):
        self.assertEqual(cli("crc", b"123456789".hex()).strip(), "29b1")
        self.assertEqual(crc16_ccitt(b"123456789"), 0x29B1)

    def test_crc_same(self):
        rng = random.Random(1)
        for blob in random_blobs(rng, 60, 300) + [bytes(range(256)), b"\xc0\xdb"]:
            self.assertEqual(cli("crc", h(blob)).strip(), f"{crc16_ccitt(blob):04x}")

    def test_atr_encode_same_bytes(self):
        rng = random.Random(2)
        cases = [(tid, seq, n) for n in (16, 64, 128)
                 for tid, seq in ((0, 0), (1, 1), (0x7AFF, 0xFFFFFFFF), (65535, 255), (3, 256))]
        cases += [(rng.randrange(65536), rng.randrange(2**32), rng.choice((16, 64, 128)))
                  for _ in range(60)]
        for tid, seq, n in cases:
            self.assertEqual(cli("atr", tid, seq, n).strip(), h(atr_encode(tid, seq, n)),
                             (tid, seq, n))

    def test_atr_check_same_verdict(self):
        rng = random.Random(3)
        frames = []
        for n in (16, 64, 128):
            good = atr_encode(5, 1000, n)
            frames += [good, good[:-1], good + b"\x00", good[:5], good[:9], b""]
            for pos in (0, 3, 6, 7, 8, len(good) // 2, len(good) - 2, len(good) - 1):
                bad = bytearray(good)
                bad[pos] ^= 0x01 << rng.randrange(8)
                frames.append(bytes(bad))
            # corrupt payload but fix the CRC -> BAD_PAYLOAD
            bp = bytearray(good)
            bp[9] ^= 0xFF
            bp[-2:] = crc16_ccitt(bytes(bp[:-2])).to_bytes(2, "big")
            frames.append(bytes(bp))
        for f in frames:
            i = atr_check(f)
            want = f"{int(i.status)} {i.test_id} {i.seq} {i.payload_len}"
            self.assertEqual(cli("check", h(f)).strip(), want, f.hex())
            # the benchmark responder (echo or NAK) must give the same bytes on both sides
            self.assertEqual(cli("respond", h(f)).strip(), h(atr_respond(f)), f.hex())

    def test_nak_same(self):
        for tid, seq, st in ((1, 0, 1), (65535, 2**32 - 1, 3), (7, 99, 4), (7, 99, 2)):
            n = atr_nak_encode(tid, seq, st)
            self.assertEqual(cli("nak", tid, seq, st).strip(), h(n))
            i = atr_nak_decode(n)
            self.assertEqual(cli("nakcheck", h(n)).strip(), f"ok {int(i.status)} {i.test_id} {i.seq}")
        bad = bytearray(atr_nak_encode(1, 2, 3))
        bad[0] ^= 1
        self.assertEqual(cli("nakcheck", h(bytes(bad))).strip(), "bad")
        self.assertEqual(cli("nakcheck", h(atr_nak_encode(1, 2, 0))).strip(), "bad")

    def test_slip_encode_same(self):
        rng = random.Random(4)
        for blob in random_blobs(rng, 40, 200) + [bytes(range(256)), b"\xc0", b"\xdb", b"\xc0\xdb\xdc\xdd"]:
            self.assertEqual(cli("slip", h(blob)).strip(), h(slip_encode(blob)))

    def test_slip_decode_same(self):
        rng = random.Random(5)
        streams = []
        for _ in range(40):  # clean streams of 1-4 frames
            streams.append(b"".join(slip_encode(b) for b in random_blobs(rng, rng.randrange(1, 5), 100)))
        for _ in range(60):  # garbage: bytes biased to the special values
            streams.append(bytes(rng.choice([0xC0, 0xDB, 0xDC, 0xDD, rng.randrange(256)])
                                 for _ in range(rng.randrange(1, 120))))
        streams.append(b"\xc0\xc0\xc0")
        streams.append(b"\xc0\x01\xdb\xc0\x02\xc0")  # escape then END
        for s in streams:
            d = SlipDecoder(max_len=512)
            want = "".join(f"frame {f.hex()}\n" for f in d.feed(s)) + f"errors {d.errors}\n"
            self.assertEqual(cli("unslip", h(s)), want, s.hex())

    def test_slip_overflow_same(self):
        s = slip_encode(bytes(600)) + slip_encode(b"ok")  # C++ driver buffer is 512
        d = SlipDecoder(max_len=512)
        want = "".join(f"frame {f.hex()}\n" for f in d.feed(s)) + f"errors {d.errors}\n"
        self.assertEqual(cli("unslip", h(s)), want)
        self.assertEqual(d.errors, 1)

    def test_lenframe_encode_same(self):
        rng = random.Random(6)
        for blob in random_blobs(rng, 40, 400):
            self.assertEqual(cli("len", h(blob)).strip(), h(lenframe_encode(blob)))

    def test_lenframe_decode_same(self):
        rng = random.Random(7)
        streams = [b"".join(lenframe_encode(b) for b in random_blobs(rng, rng.randrange(1, 5), 300))
                   for _ in range(30)]
        streams += [b"\x00\x00abc", b"\x02\x01abc", b"\x00\x03ab", b"\x00",
                    lenframe_encode(b"ok") + b"\x00\x00" + lenframe_encode(b"never")]
        streams += [bytes(rng.randrange(256) for _ in range(rng.randrange(1, 40))) for _ in range(40)]
        for s in streams:
            d = LenFrameDecoder(max_len=512)
            frames = d.feed(s)
            want = "".join(f"frame {f.hex()}\n" for f in frames) + ("ERR\n" if d.error else "") + "end\n"
            self.assertEqual(cli("unlen", h(s)), want, s.hex())


if __name__ == "__main__":
    unittest.main()
