"""Adds a random OTA password to station B's include/secrets.h (git-ignored). Bonus feature, docs/ota.md.

  cd firmware/station_b
  python make_ota_pass.py

It never prints the password. It refuses if secrets.h already has OTA_PASS (a new password would
lock you out of wireless updates until B is flashed over USB again); add --force to replace it.
After a new password: flash B once over USB (pio run -t upload), because the board must know it.
"""
import os
import re
import secrets
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SECRETS_H = os.path.join(HERE, "include", "secrets.h")
LINE_RE = re.compile(r'^[ \t]*#define[ \t]+OTA_PASS[ \t]+".*"[ \t]*\r?\n?', re.M)
NOTE = "// Wireless update (OTA) password, made by make_ota_pass.py. Never commit, never print.\n"


def main():
    force = "--force" in sys.argv[1:]
    if not os.path.exists(SECRETS_H):
        print("include/secrets.h not found. Copy include/secrets.example.h to include/secrets.h,")
        print("type the hotspot name and password into it, then run this again.")
        return 1
    # newline="" keeps the file's own line endings untouched
    with open(SECRETS_H, "r", encoding="utf-8", newline="") as f:
        text = f.read()
    if LINE_RE.search(text):
        if not force:
            print("secrets.h already has OTA_PASS. Nothing changed. (Use --force to make a new one.)")
            return 0
        text = LINE_RE.sub("", text).replace(NOTE, "")
    password = secrets.token_urlsafe(18)  # 24 characters from A-Z a-z 0-9 - _
    if text and not text.endswith("\n"):
        text += "\n"
    text += NOTE
    text += f'#define OTA_PASS "{password}"\n'
    with open(SECRETS_H, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    print("OTA_PASS added to include/secrets.h (24 characters, not shown).")
    print("Next: flash B once over USB so it knows the password:  pio run -t upload")
    return 0


if __name__ == "__main__":
    sys.exit(main())
