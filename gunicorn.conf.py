"""Production server: gunicorn -c gunicorn.conf.py app:app  (from back/).

One worker process, many threads: games, lobbies and live connections are
kept in this process's memory, so a second worker would see other games.
Every live connection holds a thread: THREADS must be more than all the
connections lib/capacity.py allows, so there are always some left for the rest.

Settings: PORT (5000), MAX_PLAYERS (30), THREADS (worked out from it)."""
import os

CONNECTIONS = int(os.environ.get("MAX_PLAYERS") or 30) * 4      # lib/capacity.TABS

bind = f"0.0.0.0:{os.environ.get('PORT', '5000')}"
workers = 1                  # never more: see above
worker_class = "gthread"
threads = int(os.environ.get("THREADS") or CONNECTIONS + 30)
timeout = 0                  # long-lived websockets: no worker timeout
graceful_timeout = 10
accesslog = "-"
errorlog = "-"
