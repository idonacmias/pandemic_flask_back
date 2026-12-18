"""Settings from back/.env (KEY=value lines; # starts a comment), for what
must not be in the code, like the mail password. A variable already set in
the environment wins over the file. load_env() runs first thing in app.py."""
import os

ENV_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")


def load_env(path=ENV_FILE):
    """Read the file into os.environ (missing file: nothing). Returns the keys read."""
    if not os.path.exists(path):
        return []
    read = []
    with open(path, encoding="utf-8") as file:
        for line in file:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if key and value and key not in os.environ:
                os.environ[key] = value
                read.append(key)
    return read
