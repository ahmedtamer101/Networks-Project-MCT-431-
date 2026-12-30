"""Act as a gateway with a WRONG (random) key, or send plaintext, and see what station B does.
  python bench/crypto_reject_test.py gateway station-b.local      (B built with PROD_ENCRYPT=1, gateway stopped)"""
import os
import socket
import sys
import time

sys.path.insert(0, sys.argv[1])
from s7gw import prodcrypt  # noqa: E402
from s7proto import LenFrameDecoder, lenframe_encode  # noqa: E402

CMD = b'{"v":1,"type":"set_rule","cmd_id":4000000001,"N":2,"K":0}'


def attempt(label, encrypted):
    s = socket.create_connection((sys.argv[2], 5000), timeout=5)
    s.settimeout(4)
    dec = LenFrameDecoder(max_len=512)
    frames = []
    while not frames:
        frames = list(dec.feed(s.recv(1024)))
    sess = prodcrypt.Session(os.urandom(16))  # random key: not the real one
    sess.take_hello(frames[0])
    print(f"[{label}] got B's hello")
    s.sendall(lenframe_encode(sess.hello()))
    time.sleep(0.2)
    s.sendall(lenframe_encode(sess.seal(CMD) if encrypted else CMD))
    t0 = time.time()
    closed, got = False, 0
    try:
        while time.time() - t0 < 4:
            data = s.recv(1024)
            if not data:
                closed = True
                break
            got += len(list(dec.feed(data)))
    except ConnectionError:
        closed = True
    except TimeoutError:
        pass
    print(f"[{label}] B closed the connection: {closed} after {time.time() - t0:.2f} s; frames from B after ours: {got}")
    s.close()


attempt("wrong key", True)
time.sleep(1)
attempt("plaintext after hello", False)
