"""How many players may be connected at once (MAX_PLAYERS, default 30), and
how large a message may be.

Every live connection holds a thread, so without a limit anyone could open
enough of them to stop the server for everybody. The check is made when the
connection itself opens (Engine.IO, before any Socket.IO event):
  * only with a login (its cookie): there is nothing to see live without one
  * at most MAX_PLAYERS different players, and TABS connections for each
  * a player whose connection drops keeps their place for KEEP_PLACE seconds:
    a full server must not lock anyone out of the game they are in
A refused browser keeps trying, so it gets in once there is a place; it asks
GET /connection why, to tell the player.
"""
import os
import threading
import time

from werkzeug.http import parse_cookie

import db as store

MAX_PLAYERS = int(os.environ.get("MAX_PLAYERS") or 30)
TABS = 4
KEEP_PLACE = 60                  # seconds
MAX_MESSAGE = 64 * 1024          # bytes, of one request or live message (real ones: under 5 KB)

NO_LOGIN = "Not logged in"
FULL = "Sorry, we are full right now"
TOO_MANY_TABS = "You have the game open in too many tabs"


class Places:
    def __init__(self, max_players=MAX_PLAYERS, tabs=TABS, keep=KEEP_PLACE, clock=time.monotonic):
        self.max_players, self.tabs, self.keep, self.clock = max_players, tabs, keep, clock
        self._lock = threading.Lock()
        self._connections = {}           # connection id -> player id
        self._left = {}                  # player id -> when their last connection closed

    def _refusal(self, player_id):
        if player_id is None:
            return NO_LOGIN
        now = self.clock()
        self._left = {p: t for p, t in self._left.items() if now - t < self.keep}
        here = list(self._connections.values())
        if here.count(player_id) >= self.tabs:
            return TOO_MANY_TABS
        taken = set(here) | set(self._left)
        if player_id not in taken and len(taken) >= self.max_players:
            return FULL
        return None

    def refusal(self, player_id):
        """Why this player can't connect now, or None."""
        with self._lock:
            return self._refusal(player_id)

    def enter(self, connection, player_id):
        """Take a place for a new connection: None, or why not."""
        with self._lock:
            why = self._refusal(player_id)
            if why is None:
                self._connections[connection] = player_id
                self._left.pop(player_id, None)
            return why

    def leave(self, connection, keep=True):
        """A connection closed. keep=False: the player logged out, so their
        place is free at once."""
        with self._lock:
            player_id = self._connections.pop(connection, None)
            if keep and player_id is not None and player_id not in self._connections.values():
                self._left[player_id] = self.clock()


def guard(app, socketio, places):
    """Ask `places` before every live connection is accepted."""
    engine = socketio.server.eio
    accept, close = engine.handlers["connect"], engine.handlers["disconnect"]

    tokens = {}                          # connection id -> its session token

    def player_of(token):
        with app.app_context():
            player = store.player_by_token(token)
            return player.id if player is not None else None

    def on_connect(connection, environ):
        token = parse_cookie(environ.get("HTTP_COOKIE", "")).get(store.SESSION_COOKIE)
        why = places.enter(connection, player_of(token))
        if why is None:
            tokens[connection] = token
        return accept(connection, environ) if why is None else why       # (text: refused, with a 401)

    def on_disconnect(connection, reason):
        token = tokens.pop(connection, None)
        places.leave(connection, keep=token is not None and player_of(token) is not None)
        return close(connection, reason)

    engine.on("connect", on_connect)
    engine.on("disconnect", on_disconnect)


places = Places()
