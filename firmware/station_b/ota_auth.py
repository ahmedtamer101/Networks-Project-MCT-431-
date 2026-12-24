"""PlatformIO extra script for the "ota" env (post:, see platformio.ini). Bonus feature, docs/ota.md.

Reads OTA_PASS from include/secrets.h (git-ignored) and gives it to espota as --auth, so the
password is never written in platformio.ini or typed on the command line. It is never printed:
PlatformIO shows only "Uploading ..." (unless you add -v, so don't), and espota logs it as <redacted>.
It must be a post: script, because the platform's own script sets the espota flags first and
would overwrite anything added earlier.
"""
import os
import re
import sys

Import("env")  # noqa: F821  (provided by PlatformIO/SCons)

secrets_h = os.path.join(env.subst("$PROJECT_INCLUDE_DIR"), "secrets.h")  # noqa: F821
password = None
if os.path.exists(secrets_h):
    with open(secrets_h, "r", encoding="utf-8") as f:
        # only a real #define line, not a commented-out example
        m = re.search(r'^[ \t]*#define[ \t]+OTA_PASS[ \t]+"([^"\\]+)"', f.read(), re.M)
    if m:
        password = m.group(1)

if password:
    env.Append(UPLOADERFLAGS=["--auth=" + password])  # noqa: F821
else:
    def _no_password(*args, **kwargs):
        sys.stderr.write(
            "OTA upload stopped: no OTA_PASS in include/secrets.h.\n"
            "Run  python make_ota_pass.py  in firmware/station_b, then flash once over USB:\n"
            "  pio run -t upload\n")
        env.Exit(1)  # noqa: F821

    env.AddPreAction("upload", _no_password)  # noqa: F821
