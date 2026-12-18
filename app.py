"""Application entry point: Flask, Socket.IO and database setup only.

Settings (environment variables):
  FRONTEND_ORIGINS  comma-separated addresses of the frontend, for HTTP and
                    Socket.IO (default http://localhost:8000,http://127.0.0.1:8000)
  SECRET_KEY        Flask's secret key. Without it a random one is made at each
                    start (nothing here needs it to survive a restart: logins
                    use their own cookie, stored in the database)
  KEEP_FINISHED_DAYS    days a finished game's record is kept after it ended (365)
  KEEP_UNFINISHED_DAYS  days an unfinished game is kept after its last move (730)
                        (statistics and scores are kept for good)
  COOKIE_SECURE     1 = send the login cookie over HTTPS only (set it when the
                    site is served over HTTPS)
  DATABASE_URL      see db.py
  TRUST_PROXY       1 = behind a reverse proxy (deploy/): take the player's
                    address from X-Forwarded-For
  PORT, THREADS     the production server (gunicorn.conf.py)
  BREVO_API_KEY, MAIL_FROM, SMTP_USER, SMTP_PASSWORD, MAIL_FROM_NAME, SMTP_HOST,
  SMTP_PORT, MAIL_MODE
                    sending email (password reset): see lib/mailer.py and .env.example
  PUBLIC_URL        where the game's pages are, for the links in emails
                    (default: the first address in FRONTEND_ORIGINS)
  (any of these may be in back/.env instead: lib/settings.py)
"""
import os
import secrets

from lib.settings import load_env

load_env()             # back/.env, before anything reads the settings

from flask import Flask
from flask_cors import CORS
from flask_socketio import SocketIO
from werkzeug.middleware.proxy_fix import ProxyFix

from db import init_db, upgrade_database
from games import restore_games, cleanup_every_day
from lobby_events import register_lobby_events
from routes import register_routes
from lib.locking import serialize_handlers
from lib.game_events import register_game_events


def create_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    if os.environ.get("TRUST_PROXY") == "1":
        # Behind one reverse proxy (Caddy in deploy/): the player's real
        # address comes from its X-Forwarded-For (the login and reset limits
        # count per address), HTTPS from X-Forwarded-Proto.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    init_db(app)   # back/instance/pandemic.db unless DATABASE_URL says otherwise

    # Cookies need credentials, and credentials need named origins (not "*").
    frontend = [o.strip() for o in os.environ.get(
        "FRONTEND_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000").split(",") if o.strip()]
    CORS(app, origins=frontend, supports_credentials=True)

    # Same origins for the live connection: another website must not be able
    # to open a socket with the player's cookie.
    socketio = SocketIO(app, cors_allowed_origins=frontend, async_mode="threading")
    serialize_handlers(socketio)     # one handler at a time: lib/locking.py

    register_routes(app)
    register_lobby_events(socketio)
    register_game_events(socketio)

    with app.app_context():
        upgrade_database()     # migrations/: creates or updates the tables
        restore_games()        # (deletes old games first: games.cleanup_old_games)
    cleanup_every_day(app, socketio)

    return app, socketio


app, socketio = create_app()


if __name__ == "__main__":
    socketio.run(app, host="0.0.0.0", port=5000, debug=True)