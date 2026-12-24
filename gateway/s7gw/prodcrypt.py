"""Bonus feature. Tests: docs/bonus_untested/encryption.md section 4.
Optional encryption of the production link gateway <-> station B (TCP 5000). OFF unless the gateway is
started with --encrypt-b. Must match firmware/station_b/src/prodcrypt.cpp byte for byte.
Spec: docs/bonus_untested/encryption.md

Inside the normal 2-byte length frame:
  hello (each side sends one, plaintext, first frame after connect): b"S7E1" + session_id (8 random bytes)
  every later frame: nonce (12 random bytes) + ciphertext + tag (16)        AES-128-GCM
  associated data (authenticated, not sent): dir (1) + sid_b (8) + sid_g (8) + seq (4, big-endian)
    dir = b"B" for frames station B sends, b"G" for frames the gateway sends; seq = 0, 1, 2 .. per direction
A frame from another connection, from the other direction, an old (replayed) or a reordered frame fails.

The key is a pre-shared 16-byte key, "prod_key" (32 hex characters) in gateway/secrets.json,
made by gateway/make_prod_key.py. It is never printed or logged."""
import os
import struct

# The 'cryptography' package is imported only when a Session is made, so the gateway still runs
# without it when encryption is off (the default).

MAGIC = b"S7E1"
SID_LEN = 8
HELLO_LEN = len(MAGIC) + SID_LEN
NONCE_LEN = 12
TAG_LEN = 16
OVERHEAD = NONCE_LEN + TAG_LEN


class CryptoError(Exception):
    """A frame that must not be trusted. The caller closes the connection."""


def key_from_hex(text) -> bytes:
    if not isinstance(text, str) or len(text) != 32:
        raise ValueError("prod_key must be 32 hex characters (16 bytes)")
    return bytes.fromhex(text)  # ValueError if not hex


def load_key(secrets: dict) -> bytes:
    """secrets = the dict from secrets_file.load(). Raises ValueError if there is no usable key."""
    if not secrets or "prod_key" not in secrets:
        raise ValueError("no prod_key in gateway/secrets.json (run: python gateway/make_prod_key.py)")
    return key_from_hex(secrets["prod_key"])


class Session:
    """One TCP connection. me/peer are b"G" (gateway) or b"B" (station B). A new connection needs a
    new Session: fresh random session id, counters back to 0."""

    def __init__(self, key: bytes, me: bytes = b"G", peer: bytes = b"B", rand=os.urandom):
        if len(key) != 16:
            raise ValueError("key must be 16 bytes")
        if {me, peer} != {b"G", b"B"}:
            raise ValueError("me/peer must be b'G' and b'B'")
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        self._aead = AESGCM(key)
        self._rand = rand
        self.me, self.peer = me, peer
        self.my_sid = rand(SID_LEN)
        self.peer_sid = None
        self.tx_seq = 0
        self.rx_seq = 0

    @property
    def ready(self) -> bool:
        return self.peer_sid is not None

    def hello(self) -> bytes:
        return MAGIC + self.my_sid

    def take_hello(self, frame: bytes):
        if len(frame) != HELLO_LEN or frame[:4] != MAGIC:
            raise CryptoError("expected the peer's hello (is encryption on at both ends?)")
        self.peer_sid = bytes(frame[4:])

    def _aad(self, direction: bytes, seq: int) -> bytes:
        sid = {self.me: self.my_sid, self.peer: self.peer_sid}
        return direction + sid[b"B"] + sid[b"G"] + struct.pack(">I", seq)

    def seal(self, plaintext: bytes) -> bytes:
        if not self.ready:
            raise CryptoError("no session yet (hello not received)")
        if not plaintext or self.tx_seq >= 0xFFFFFFFF:
            raise CryptoError("empty message or sequence exhausted")
        nonce = self._rand(NONCE_LEN)
        body = nonce + self._aead.encrypt(nonce, plaintext, self._aad(self.me, self.tx_seq))
        self.tx_seq += 1
        return body

    def open(self, frame: bytes) -> bytes:
        if not self.ready:
            raise CryptoError("no session yet (hello not received)")
        if len(frame) <= OVERHEAD:
            raise CryptoError("frame too short")
        from cryptography.exceptions import InvalidTag
        nonce, rest = frame[:NONCE_LEN], frame[NONCE_LEN:]
        try:
            pt = self._aead.decrypt(nonce, rest, self._aad(self.peer, self.rx_seq))
        except InvalidTag:
            raise CryptoError("authentication failed (forged, corrupted, replayed, reordered or wrong key)")
        self.rx_seq += 1
        return pt
