"""Unit tests of the optional encryption. Results: docs/bonus_untested/encryption.md section 4.
Optional encryption of the production link (gateway/s7gw/prodcrypt.py, TcpLink crypto_key=...).
Python only: they do NOT prove that the C++ side (firmware/station_b/src/prodcrypt.cpp) matches.
Run (from the repo root):
  python -I -m unittest discover -s gateway/tests -t gateway -p test_prodcrypt.py -v"""
import asyncio
import importlib.util
import json
import unittest

from s7gw import prodcrypt
from s7proto import LenFrameDecoder, lenframe_encode

HAVE_CRYPTO = importlib.util.find_spec("cryptography") is not None
KEY = bytes(range(16))


def pair(key_g=KEY, key_b=KEY):
    """A gateway session and a station-B session that have exchanged hellos."""
    g = prodcrypt.Session(key_g, me=b"G", peer=b"B")
    b = prodcrypt.Session(key_b, me=b"B", peer=b"G")
    g.take_hello(b.hello())
    b.take_hello(g.hello())
    return g, b


@unittest.skipUnless(HAVE_CRYPTO, "needs the 'cryptography' package")
class SessionTests(unittest.TestCase):
    def test_round_trip_both_directions(self):
        g, b = pair()
        for i in range(3):
            self.assertEqual(b.open(g.seal(b'{"n":%d}' % i)), b'{"n":%d}' % i)
            self.assertEqual(g.open(b.seal(b'{"m":%d}' % i)), b'{"m":%d}' % i)

    def test_overhead(self):
        g, _ = pair()
        self.assertEqual(len(g.seal(b"x" * 50)), 50 + prodcrypt.OVERHEAD)

    def test_hello_format(self):
        g = prodcrypt.Session(KEY)
        h = g.hello()
        self.assertEqual(len(h), prodcrypt.HELLO_LEN)
        self.assertEqual(h[:4], b"S7E1")

    def test_plaintext_instead_of_hello_is_refused(self):
        g = prodcrypt.Session(KEY)
        with self.assertRaises(prodcrypt.CryptoError):
            g.take_hello(b'{"v":1,"type":"hb"}')

    def test_no_seal_before_hello(self):
        with self.assertRaises(prodcrypt.CryptoError):
            prodcrypt.Session(KEY).seal(b"x")

    def test_corrupted_byte_fails(self):
        g, b = pair()
        f = bytearray(g.seal(b'{"v":1}'))
        f[prodcrypt.NONCE_LEN] ^= 0x01
        with self.assertRaises(prodcrypt.CryptoError):
            b.open(bytes(f))

    def test_replay_fails(self):
        g, b = pair()
        f = g.seal(b'{"job":1}')
        b.open(f)
        with self.assertRaises(prodcrypt.CryptoError):
            b.open(f)

    def test_reorder_fails(self):
        g, b = pair()
        f0, f1 = g.seal(b"a"), g.seal(b"b")
        with self.assertRaises(prodcrypt.CryptoError):
            b.open(f1)
        del f0

    def test_reflection_fails(self):
        g, _ = pair()
        with self.assertRaises(prodcrypt.CryptoError):
            g.open(g.seal(b"echo me"))   # a gateway frame sent back to the gateway

    def test_frame_from_older_connection_fails(self):
        g1, _ = pair()
        _, b2 = pair()
        with self.assertRaises(prodcrypt.CryptoError):
            b2.open(g1.seal(b'{"job":1}'))

    def test_wrong_key_fails(self):
        g, b = pair(key_b=bytes(16))
        with self.assertRaises(prodcrypt.CryptoError):
            b.open(g.seal(b"x"))

    def test_short_frame_fails(self):
        _, b = pair()
        with self.assertRaises(prodcrypt.CryptoError):
            b.open(b"\x00" * prodcrypt.OVERHEAD)

    def test_key_from_hex(self):
        self.assertEqual(prodcrypt.key_from_hex("00" * 16), bytes(16))
        for bad in ("00" * 15, "zz" * 16, None):
            with self.assertRaises(ValueError):
                prodcrypt.key_from_hex(bad)
        with self.assertRaises(ValueError):
            prodcrypt.load_key({"token": "t"})


class _Log:
    def __init__(self):
        self.rows = []

    def write(self, link, direction, **f):
        self.rows.append((link, direction, f))

    def say(self, text):
        self.rows.append(("say", text))


@unittest.skipUnless(HAVE_CRYPTO, "needs the 'cryptography' package")
class TcpLinkLoopbackTests(unittest.IsolatedAsyncioTestCase):
    """TcpLink against a fake station B on 127.0.0.1 that speaks the same protocol."""

    async def _fake_b(self, reader, writer, key, got):
        b = prodcrypt.Session(key, me=b"B", peer=b"G")
        writer.write(lenframe_encode(b.hello()))
        await writer.drain()
        dec = LenFrameDecoder(max_len=512)
        while True:
            data = await reader.read(1024)
            if not data:
                break
            for frame in dec.feed(data):
                if not b.ready:
                    b.take_hello(frame)
                    hb = {"v": 1, "type": "hb", "dev": "station_b", "seq": 0}
                    writer.write(lenframe_encode(b.seal(json.dumps(hb).encode())))
                    await writer.drain()
                    continue
                got.append(json.loads(b.open(frame)))
        writer.close()

    async def _run(self, gw_key, b_key):
        from s7gw.links import TcpLink
        got_by_b, got_by_gw = [], []
        server = await asyncio.start_server(lambda r, w: self._fake_b(r, w, b_key, got_by_b), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        log = _Log()
        link = TcpLink("127.0.0.1", port, log, got_by_gw.append, lambda: None, retry_s=0.05, crypto_key=gw_key)
        await link.start()
        for _ in range(100):
            if got_by_gw:
                break
            await asyncio.sleep(0.02)
        if link.up:
            await link.send({"v": 1, "type": "set_rule", "cmd_id": 5, "N": 7, "K": 3})
            await asyncio.sleep(0.1)
        link.stop()
        server.close()
        await asyncio.gather(link._task, return_exceptions=True)
        return got_by_gw, got_by_b, log

    async def test_encrypted_round_trip(self):
        got_by_gw, got_by_b, _ = await self._run(KEY, KEY)
        self.assertEqual(got_by_gw[0]["type"], "hb")
        self.assertEqual(got_by_b, [{"v": 1, "type": "set_rule", "cmd_id": 5, "N": 7, "K": 3}])

    async def test_wrong_key_never_delivers(self):
        got_by_gw, _, log = await self._run(KEY, bytes(16))
        self.assertEqual(got_by_gw, [])
        self.assertTrue(any(r[1] == "evt" and r[2].get("event") == "crypto_fail" for r in log.rows if len(r) == 3))


if __name__ == "__main__":
    unittest.main()
