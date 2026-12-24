"""Creates the Mosquitto password file and the gateway's secrets file with random passwords.

  python mosquitto/make_users.py                  (run from the repo root)
  python mosquitto/make_users.py --add station_b  (add ONE user, keep every other password)

Writes (both are git-ignored, never commit them):
  mosquitto/passwd       the broker's password file (hashed)
  gateway/secrets.json   the passwords and the command token, for the gateway and for you
It never prints a password. It refuses to overwrite existing files unless you add --force
(a new run changes every password, so old clients stop working).
--add station_b also appends MQTT_HOST/MQTT_USER/MQTT_PASS to firmware/station_b/include/secrets.h
(git-ignored), so station B can log in for the MQTT benchmark. Re-flash B and restart the broker after it."""
import json
import os
import secrets
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASSWD = os.path.join(ROOT, "mosquitto", "passwd")
SECRETS = os.path.join(ROOT, "gateway", "secrets.json")
TOOL = r"C:\Program Files\mosquitto\mosquitto_passwd.exe"
USERS = ["gateway", "operator", "viewer"]   # station_b is added with --add (MQTT benchmark responder)
ADDABLE = ["station_a", "station_b"]          # users in the ACL that can be added later
B_SECRETS = os.path.join(ROOT, "firmware", "station_b", "include", "secrets.h")
HOTSPOT_IP = "192.168.137.1"                  # Windows mobile hotspot address of this PC


def passwd_line(user, password):
    """One hashed line for the password file, made with mosquitto_passwd (see the note in main)."""
    tmp = PASSWD + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    r = subprocess.run([TOOL, "-c", "-b", tmp, user, password], capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(tmp):
        raise RuntimeError(f"mosquitto_passwd failed for user {user} (exit {r.returncode})")
    # The tool also leaves the file with a broken permission list that even its owner cannot read.
    # Resetting it to the normal inherited permissions fixes that (it only touches this temp file).
    subprocess.run(["icacls", tmp, "/reset"], capture_output=True)
    with open(tmp, "r", encoding="utf-8") as f:
        line = f.read().strip()
    os.remove(tmp)
    return line


def add_user(user):
    if user not in ADDABLE:
        print(f"--add accepts only: {', '.join(ADDABLE)}")
        return 1
    if not (os.path.exists(PASSWD) and os.path.exists(SECRETS)):
        print("Run once without --add first (it makes the password file and secrets.json).")
        return 1
    with open(SECRETS, "r", encoding="utf-8") as f:
        sec = json.load(f)
    with open(PASSWD, "r", encoding="utf-8") as f:
        lines = [ln.strip() for ln in f if ln.strip()]
    if user in sec["mqtt"]["users"] or any(ln.split(":", 1)[0] == user for ln in lines):
        print(f"user {user} already exists. Nothing changed.")
        return 1
    pw = secrets.token_urlsafe(18)
    try:
        lines.append(passwd_line(user, pw))
    except RuntimeError as e:
        print(e)
        return 2
    with open(PASSWD, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    sec["mqtt"]["users"][user] = pw
    with open(SECRETS, "w", encoding="utf-8") as f:
        json.dump(sec, f, indent=2)
    print(f"added user {user} to {os.path.relpath(PASSWD, ROOT)} and {os.path.relpath(SECRETS, ROOT)}. Password not shown.")
    if user == "station_b":
        if not os.path.exists(B_SECRETS):
            print(f"{os.path.relpath(B_SECRETS, ROOT)} does not exist yet: copy secrets.example.h to it first, "
                  "then copy the station_b password from gateway/secrets.json into it by hand.")
            return 0
        with open(B_SECRETS, "r", encoding="utf-8") as f:
            text = f.read()
        if "MQTT_USER" in text and "// #define MQTT_USER" not in text:
            print("secrets.h already has MQTT_USER: not changed. Put the new password there by hand.")
            return 0
        with open(B_SECRETS, "a", encoding="utf-8", newline="\n") as f:
            f.write(f'\n// MQTT login (added by mosquitto/make_users.py --add station_b)\n'
                    f'#define MQTT_HOST "{HOTSPOT_IP}"\n#define MQTT_USER "station_b"\n#define MQTT_PASS "{pw}"\n')
        print(f"appended MQTT_HOST/MQTT_USER/MQTT_PASS to {os.path.relpath(B_SECRETS, ROOT)}.")
    print("Now restart the broker (it reads the password file only at start) and re-flash station B.")
    return 0


def main():
    if "--add" in sys.argv:
        i = sys.argv.index("--add")
        if i + 1 >= len(sys.argv):
            print("usage: python mosquitto/make_users.py --add station_b")
            return 1
        return add_user(sys.argv[i + 1])
    force = "--force" in sys.argv
    if (os.path.exists(PASSWD) or os.path.exists(SECRETS)) and not force:
        print("passwd or secrets.json already exists. Nothing changed. Use --force to make new passwords.")
        return 1
    # mosquitto_passwd 2.1.4 on Windows can create a file but fails when adding a second user to it
    # ("Bad file descriptor"). So: one small file per user, then join the lines (one line per user).
    pw = {u: secrets.token_urlsafe(18) for u in USERS}
    lines = []
    for u in USERS:
        try:
            lines.append(passwd_line(u, pw[u]))
        except RuntimeError as e:
            print(e)
            return 2
    with open(PASSWD, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    with open(SECRETS, "w", encoding="utf-8") as f:
        json.dump({"mqtt": {"host": "127.0.0.1", "port": 1883, "users": pw}, "token": secrets.token_urlsafe(24)}, f, indent=2)
    print(f"created {os.path.relpath(PASSWD, ROOT)} and {os.path.relpath(SECRETS, ROOT)} (users: {', '.join(USERS)}). Passwords not shown.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
