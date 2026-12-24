"""Prints a build flag with the git commit of the firmware, for PlatformIO's build_flags.
Each board reports it in its heartbeat ("fw"), so every benchmark CSV records the firmware that
really ran. "-dirty" is added when firmware/ has changes that are not committed yet."""
import os
import subprocess

here = os.path.dirname(os.path.abspath(__file__))


def git(*args):
    try:
        return subprocess.run(["git", *args], cwd=here, capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        return ""


rev = git("rev-parse", "--short=7", "HEAD") or "unknown"
if git("status", "--porcelain", "--untracked-files=no", "--", "."):
    rev += "-dirty"
print(f"'-DFW_COMMIT=\"{rev}\"'")
