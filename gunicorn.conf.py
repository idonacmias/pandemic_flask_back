"""Production server: gunicorn -c gunicorn.conf.py app:app  (from back/).

One worker process, many threads: games, lobbies and live connections are
kept in this process's memory, so a second worker would see other games.
Every Socket.IO connection holds a thread, so THREADS limits how many
players can be connected at once.

Settings: PORT (5000), THREADS (100)."""
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '5000')}"
workers = 1                  # never more: see above
worker_class = "gthread"
threads = int(os.environ.get("THREADS", "100"))
timeout = 0                  # long-lived websockets: no worker timeout
graceful_timeout = 10
accesslog = "-"
errorlog = "-"
