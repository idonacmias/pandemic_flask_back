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
  TRUST_PROXY       N = behind N reverse proxies (Render: 1): take the player's
                    address from X-Forwarded-For
  STATIC_DIR        the built frontend: served at /, this server moves to /api
                    (lib/serve_front.py; set in the Dockerfile)
  RENDER_EXTERNAL_URL  (set by Render) the default for FRONTEND_ORIGINS
  MAX_PLAYERS       players connected at once (30; lib/capacity.py)
  PLAYERS_PER_ADDRESS   of them, from one internet address (5)
  NEW_PLAYERS_PER_HOUR, ROOMS_PER_HOUR
                    from one internet address (30, 20; lib/limits.py)
  PORT, THREADS     the production server (gunicorn.conf.py)
  BREVO_API_KEY, MAIL_FROM, SMTP_USER, SMTP_PASSWORD, MAIL_FROM_NAME, SMTP_HOST,
  SMTP_PORT, MAIL_MODE
                    sending email (password reset): see lib/mailer.py and .env.example
  ERROR_EMAIL       errors of the server are emailed there (lib/alerts.py)
  PUBLIC_URL        where the game's pages are, for the links in emails and
                    the way back from Google (default: the first address in FRONTEND_ORIGINS)
  GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET
                    log in with Google: lib/google_login.py, README.md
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

from db import database_url, init_db, upgrade_database
from games import restore_games, cleanup_every_day
from lobby_events import register_lobby_events, forget_absent_players
from routes import register_routes
from lib import alerts, capacity, door
from lib.headers import SafeHeaders
from lib.locking import serialize_handlers
from lib.serve_front import FrontAndApi
from lib.game_events import register_game_events


def create_app():
    alerts.watch_background()
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    app.config["MAX_CONTENT_LENGTH"] = capacity.MAX_MESSAGE      # a larger request: 413, unread
    init_db(app)   # back/instance/pandemic.db unless DATABASE_URL says otherwise

    # Cookies need credentials, and credentials need named origins (not "*").
    # On Render the default is the service's own address (RENDER_EXTERNAL_URL).
    default = os.environ.get("RENDER_EXTERNAL_URL") or "http://localhost:8000,http://127.0.0.1:8000"
    frontend = [o.strip() for o in os.environ.get("FRONTEND_ORIGINS", default).split(",") if o.strip()]
    os.environ.setdefault("FRONTEND_ORIGINS", ",".join(frontend))      # the emails' links (lib/account_mail.py)
    CORS(app, origins=frontend, supports_credentials=True)

    # Same origins for the live connection: another website must not be able
    # to open a socket with the player's cookie.
    socketio = SocketIO(app, cors_allowed_origins=frontend, async_mode="threading",
                        max_http_buffer_size=capacity.MAX_MESSAGE)
    serialize_handlers(socketio)     # one handler at a time: lib/locking.py
    capacity.guard(app, socketio, capacity.places)       # at most MAX_PLAYERS at once

    if os.environ.get("STATIC_DIR"):
        # production: the built frontend at /, this server under /api
        app.wsgi_app = FrontAndApi(app.wsgi_app, os.environ["STATIC_DIR"])
    app.wsgi_app = SafeHeaders(app.wsgi_app)             # (the pages' answers too)
    hops = int(os.environ.get("TRUST_PROXY") or 0)
    if hops:
        # Behind that many reverse proxies (Render: 1): the player's real
        # address comes from X-Forwarded-For (the login and reset limits count
        # per address), HTTPS from X-Forwarded-Proto. Outermost, so all see it.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=1, x_host=1)
    if os.environ.get("RENDER") and database_url().startswith("sqlite"):
        print("[db] WARNING: SQLite on Render: every restart wipes the games and accounts. Set DATABASE_URL.")

    door.for_requests(app)
    register_routes(app)
    register_lobby_events(socketio)
    register_game_events(socketio)

    with app.app_context():
        upgrade_database()     # migrations/: creates or updates the tables
        restore_games()        # (deletes old games first: games.cleanup_old_games)
    forget_absent_players(app, socketio)
    cleanup_every_day(app, socketio)
    capacity.look_around_often(socketio, capacity.places)

    return app, socketio


app, socketio = create_app()


if __name__ == "__main__":
    socketio.run(app, host="0.0.0.0", port=5000, debug=True)