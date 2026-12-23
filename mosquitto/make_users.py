"""Creates the Mosquitto password file and the gateway's secrets file with random passwords.

  python mosquitto/make_users.py            (run from the repo root)

Writes (both are git-ignored, never commit them):
  mosquitto/passwd       the broker's password file (hashed)
  gateway/secrets.json   the passwords and the command token, for the gateway and for you
It never prints a password. It refuses to overwrite existing files unless you add --force
(a new run changes every password, so old clients stop working)."""
import json
import os
import secrets
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASSWD = os.path.join(ROOT, "mosquitto", "passwd")
SECRETS = os.path.join(ROOT, "gateway", "secrets.json")
TOOL = r"C:\Program Files\mosquitto\mosquitto_passwd.exe"
USERS = ["gateway", "operator", "viewer"]   # station_a / station_b are in the ACL but do not use MQTT yet


def main():
    force = "--force" in sys.argv
    if (os.path.exists(PASSWD) or os.path.exists(SECRETS)) and not force:
        print("passwd or secrets.json already exists. Nothing changed. Use --force to make new passwords.")
        return 1
    # mosquitto_passwd 2.1.4 on Windows can create a file but fails when adding a second user to it
    # ("Bad file descriptor"). So: one small file per user, then join the lines (one line per user).
    pw = {u: secrets.token_urlsafe(18) for u in USERS}
    lines = []
    for u in USERS:
        tmp = PASSWD + ".tmp"
        if os.path.exists(tmp):
            os.remove(tmp)
        r = subprocess.run([TOOL, "-c", "-b", tmp, u, pw[u]], capture_output=True, text=True)
        if r.returncode != 0 or not os.path.exists(tmp):
            print(f"mosquitto_passwd failed for user {u} (exit {r.returncode})")
            return 2
        # The tool also leaves the file with a broken permission list that even its owner cannot read.
        # Resetting it to the normal inherited permissions fixes that (it only touches this temp file).
        subprocess.run(["icacls", tmp, "/reset"], capture_output=True)
        with open(tmp, "r", encoding="utf-8") as f:
            lines.append(f.read().strip())
        os.remove(tmp)
    with open(PASSWD, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    with open(SECRETS, "w", encoding="utf-8") as f:
        json.dump({"mqtt": {"host": "127.0.0.1", "port": 1883, "users": pw}, "token": secrets.token_urlsafe(24)}, f, indent=2)
    print(f"created {os.path.relpath(PASSWD, ROOT)} and {os.path.relpath(SECRETS, ROOT)} (users: {', '.join(USERS)}). Passwords not shown.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
