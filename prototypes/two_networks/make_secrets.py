"""Create sketch/include/secrets.h from the template with a random MQTT topic. Never overwrites."""
import os
import secrets

inc = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sketch", "include")
out = os.path.join(inc, "secrets.h")
if os.path.exists(out):
    print("secrets.h already exists: nothing changed")
else:
    with open(os.path.join(inc, "secrets.example.h"), encoding="utf-8") as f:
        text = f.read()
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text.replace("CHANGE_ME", secrets.token_hex(12)))
    print("created", out)
    print("now type the phone hotspot name and password into it")
