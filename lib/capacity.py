"""How many players may be connected at once (MAX_PLAYERS, default 30), and
how large a message may be.

Every live connection holds a thread, so without a limit anyone could open
enough of them to stop the server for everybody. The check is made when the
connection itself opens (Engine.IO, before any Socket.IO event):
  * only with a login (its cookie): there is nothing to see live without one
  * at most MAX_PLAYERS different players, and TABS connections for each
  * at most PER_ADDRESS different players from one internet address, so one
    person can't take all the places (a home shares one address)
  * a player whose connection drops keeps their place for KEEP_PLACE seconds:
    a full server must not lock anyone out of the game they are in
A restart empties the places: for AFTER_START seconds the browsers that were
waiting outside (they say so: ?waiting=1) let those who were in go first.

A refused browser keeps trying, so it gets in once there is a place; it asks
GET /connection why, to tell the player.

While players wait for a place, those who haven't touched the page for
IDLE_AFTER seconds (the page sends "active") are asked "are you still here?",
the longest away first, as many as are waiting. No answer within ANSWER_IN
seconds: the place is free. They keep their seat in their games.
"""
import ipaddress
import os
import threading
import time
from urllib.parse import parse_qs

from flask import request
from werkzeug.http import parse_cookie

import db as store
from lib import alerts

MAX_PLAYERS = int(os.environ.get("MAX_PLAYERS") or 30)
PER_ADDRESS = int(os.environ.get("PLAYERS_PER_ADDRESS") or 5)
TABS = 4
KEEP_PLACE = 60                  # seconds
AFTER_START = 15                 # seconds (a browser tries again every 7 at most)
IDLE_AFTER = 15 * 60             # seconds
ANSWER_IN = 60                   # seconds
WAITING = 20                     # seconds since the last try (a waiting browser tries every few)
LOOK_EVERY = 5                   # seconds
MAX_MESSAGE = 64 * 1024          # bytes, of one request or live message (real ones: under 5 KB)

NO_LOGIN = "Not logged in"
FULL = "Sorry, we are full right now"
FULL_ADDRESS = "Too many players from your internet connection"
TOO_MANY_TABS = "You have the game open in too many tabs"


def same_home(address):
    """The address to count by: an IPv6 connection has a whole /64 of them."""
    try:
        ip = ipaddress.ip_address(address or "")
    except ValueError:
        return address or None
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((ip, 64), strict=False))
    return str(ip)


class Places:
    def __init__(self, max_players=MAX_PLAYERS, tabs=TABS, keep=KEEP_PLACE, per_address=PER_ADDRESS,
                 idle_after=IDLE_AFTER, answer_in=ANSWER_IN, clock=time.monotonic):
        self.max_players, self.tabs, self.keep, self.per_address = max_players, tabs, keep, per_address
        self.idle_after, self.answer_in, self.clock = idle_after, answer_in, clock
        self._lock = threading.Lock()
        self._started = clock()
        self._connections = {}           # connection id -> (player id, address)
        self._left = {}                  # player id -> (when their last connection closed, address)
        self._active = {}                # player id -> when they last touched the page
        self._asked = {}                 # player id -> until when they may answer "still here"
        self._waiting = {}               # player id -> their last try to get in a full server

    def _taken(self):
        """Who has a place: {player id: their addresses}."""
        now = self.clock()
        self._left = {p: (t, a) for p, (t, a) in self._left.items() if now - t < self.keep}
        taken = {}
        for player_id, address in [*self._connections.values(), *((p, a) for p, (_, a) in self._left.items())]:
            taken.setdefault(player_id, set()).add(address)
        self._active = {p: t for p, t in self._active.items() if p in taken}
        return taken

    def _refusal(self, player_id, address):
        if player_id is None:
            return NO_LOGIN
        if sum(p == player_id for p, _ in self._connections.values()) >= self.tabs:
            return TOO_MANY_TABS
        taken = self._taken()
        if player_id in taken:
            return None
        if address is not None and sum(address in places for places in taken.values()) >= self.per_address:
            return FULL_ADDRESS
        return FULL if len(taken) >= self.max_players else None

    def refusal(self, player_id, address=None):
        """Why this player can't connect now, or None."""
        with self._lock:
            return self._refusal(player_id, same_home(address))

    def enter(self, connection, player_id, address=None, waiting=False):
        """Take a place for a new connection: None, or why not. waiting: this
        browser was refused before, and has waited for a place since."""
        address = same_home(address)
        with self._lock:
            why = self._refusal(player_id, address)
            if why is None and waiting and self.clock() - self._started < AFTER_START:
                return FULL
            if why is None:
                self._connections[connection] = (player_id, address)
                self._left.pop(player_id, None)
                self._waiting.pop(player_id, None)
                self._active.setdefault(player_id, self.clock())     # (reconnecting by itself is not a sign of life)
            elif why == FULL:
                self._waiting[player_id] = self.clock()
            return why

    def leave(self, connection, keep=True):
        """A connection closed. keep=False: the player logged out, so their
        place is free at once."""
        with self._lock:
            player_id, address = self._connections.pop(connection, (None, None))
            if player_id is None or any(p == player_id for p, _ in self._connections.values()):
                return
            self._asked.pop(player_id, None)
            if keep:
                self._left[player_id] = (self.clock(), address)

    def active(self, connection):
        """The player of this connection touched the page."""
        with self._lock:
            player_id = self._connections.get(connection, (None, None))[0]
            if player_id is not None:
                self._active[player_id] = self.clock()
                self._asked.pop(player_id, None)

    def look_around(self):
        """(connections to ask "still here?", connections whose place was
        given away), to call every few seconds."""
        with self._lock:
            now, taken = self.clock(), self._taken()
            self._waiting = {p: t for p, t in self._waiting.items() if now - t < WAITING and p not in taken}
            needed = len(self._waiting) - max(0, self.max_players - len(taken))
            out = []
            for player_id in [p for p, until in self._asked.items() if until <= now]:
                del self._asked[player_id]
                if needed > 0:                      # (else nobody is waiting any more: they stay)
                    out.append(player_id)
                    needed -= 1
            gone = self._of(out)
            for connection in gone:
                del self._connections[connection]
            here = {p for p, _ in self._connections.values()} - set(self._asked)
            away = sorted((p for p in here if now - self._active.get(p, now) >= self.idle_after),
                          key=lambda p: self._active[p])
            ask = away[:max(0, needed - len(self._asked))]
            for player_id in ask:
                self._asked[player_id] = now + self.answer_in
            return self._of(ask), gone

    def _of(self, player_ids):
        return [c for c, (p, _) in self._connections.items() if p in player_ids]


def guard(app, socketio, places):
    """Ask `places` before every live connection is accepted, and hear from
    the pages that someone is there."""
    engine = socketio.server.eio
    accept, close = engine.handlers["connect"], engine.handlers["disconnect"]

    tokens = {}                          # connection id -> its session token

    def player_of(token):
        with app.app_context():
            player = store.player_by_token(token)
            return player.id if player is not None else None

    def on_connect(connection, environ):
        token = parse_cookie(environ.get("HTTP_COOKIE", "")).get(store.SESSION_COOKIE)
        waiting = "waiting" in parse_qs(environ.get("QUERY_STRING", ""))
        why = places.enter(connection, player_of(token), environ.get("REMOTE_ADDR"), waiting)
        if why is None:
            tokens[connection] = token
        return accept(connection, environ) if why is None else why       # (text: refused, with a 401)

    def on_disconnect(connection, reason):
        token = tokens.pop(connection, None)
        places.leave(connection, keep=token is not None and player_of(token) is not None)
        return close(connection, reason)

    engine.on("connect", on_connect)
    engine.on("disconnect", on_disconnect)

    @socketio.on("active")
    def on_active(*_):
        places.active(socketio.server.manager.eio_sid_from_sid(request.sid, "/"))


def free_idle_places(socketio, places):
    """One look (see Places.look_around): ask those who seem away, and close
    the connections of those who didn't answer."""
    server = socketio.server
    ask, gone = places.look_around()
    for connection in ask:
        sid = server.manager.sid_from_eio_sid(connection, "/")
        if sid:
            socketio.emit("still_here", {"seconds": places.answer_in}, to=sid)
    for connection in gone:
        sid = server.manager.sid_from_eio_sid(connection, "/")
        if sid:
            socketio.emit("place_given", to=sid)
            server.disconnect(sid)
    if gone:
        socketio.sleep(1)                # (the page reads it and leaves; a sleeping one is closed here)
        for connection in gone:
            socket = server.eio.sockets.get(connection)
            if socket is not None:       # (wait=False: if it is closing right now, nobody sends its
                socket.close(wait=False) # last messages any more, and waiting for that never ends)


def close_connections(socketio, sids):
    """End these live connections. Not a goodbye (server.disconnect): the
    pages try again by themselves, and get in if their login still counts."""
    server = socketio.server
    for sid in sids:
        socket = server.eio.sockets.get(server.manager.eio_sid_from_sid(sid, "/"))
        if socket is not None:
            socket.close(wait=False)     # (free_idle_places says why)
        else:
            server.disconnect(sid)       # (closed already, or a test's client)


def look_around_often(socketio, places):
    """In the background: free_idle_places every LOOK_EVERY seconds."""
    def loop():
        while True:
            socketio.sleep(LOOK_EVERY)
            try:
                free_idle_places(socketio, places)
            except Exception as e:       # try again at the next look
                alerts.report("looking for idle players failed", e)
    socketio.start_background_task(loop)


places = Places()
