"""Reads gateway/secrets.json (git-ignored; made by mosquitto/make_users.py). Never print its contents.
Shape: {"mqtt": {"host": "127.0.0.1", "port": 1883, "users": {"gateway": "...", "operator": "...",
"viewer": "..."}}, "token": "..."}. Template: gateway/secrets.example.json."""
import json
import os


def default_path():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "secrets.json")


def load(path=None):
    """Returns the dict, or None if the file does not exist. A broken file raises ValueError."""
    path = path or default_path()
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        d = json.load(f)
    try:
        ok = (isinstance(d["token"], str) and d["token"] and isinstance(d["mqtt"]["users"]["gateway"], str)
              and isinstance(d["mqtt"]["port"], int))
    except (KeyError, TypeError):
        ok = False
    if not ok:
        raise ValueError(f"{path} is missing keys (see gateway/secrets.example.json)")
    return d
