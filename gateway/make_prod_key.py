"""UNTESTED (branch bonus-untested). Never run.
Makes the pre-shared key for the optional encryption of the production link B <-> gateway.

  python gateway/make_prod_key.py            (run from the repo root, AFTER mosquitto/make_users.py)
  python gateway/make_prod_key.py --force    (make a NEW key; old key stops working on both sides)

Writes (both git-ignored, never commit them):
  gateway/secrets.json                        "prod_key": 32 hex characters (16 random bytes)
  firmware/station_b/include/secrets.h        #define PROD_KEY_HEX "<same key>"
It never prints the key. Note: mosquitto/make_users.py --force rewrites secrets.json and so DELETES
prod_key: run this script again after it (and re-flash B).
Encryption is used only if B is built with -DPROD_ENCRYPT=1 AND the gateway is started with --encrypt-b.
Spec: docs/bonus_untested/encryption.md"""
import json
import os
import re
import secrets
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECRETS = os.path.join(ROOT, "gateway", "secrets.json")
B_SECRETS = os.path.join(ROOT, "firmware", "station_b", "include", "secrets.h")
DEFINE_RE = re.compile(r'^\s*#define\s+PROD_KEY_HEX\s+"[^"]*"\s*$', re.M)


def main():
    force = "--force" in sys.argv
    if not os.path.exists(SECRETS):
        print("gateway/secrets.json does not exist: run  python mosquitto/make_users.py  first.")
        return 1
    if not os.path.exists(B_SECRETS):
        print("firmware/station_b/include/secrets.h does not exist: copy secrets.example.h to it first.")
        return 1
    with open(SECRETS, "r", encoding="utf-8") as f:
        sec = json.load(f)
    with open(B_SECRETS, "r", encoding="utf-8") as f:
        text = f.read()
    if ("prod_key" in sec or DEFINE_RE.search(text)) and not force:
        print("a production key already exists. Nothing changed. Use --force to make a new one.")
        return 1

    key = secrets.token_hex(16)  # 32 hex characters
    sec["prod_key"] = key
    with open(SECRETS, "w", encoding="utf-8") as f:
        json.dump(sec, f, indent=2)
    line = f'#define PROD_KEY_HEX "{key}"'
    if DEFINE_RE.search(text):
        text = DEFINE_RE.sub(line, text, count=1)
    else:
        text = text.rstrip("\n") + "\n\n// Production link key (added by gateway/make_prod_key.py, UNTESTED feature)\n" + line + "\n"
    with open(B_SECRETS, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print("wrote prod_key to gateway/secrets.json and PROD_KEY_HEX to station_b secrets.h. Key not shown.")
    print("To use it: build B with -DPROD_ENCRYPT=1, flash B, start the gateway with --encrypt-b.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
