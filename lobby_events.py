"""Socket events of the lobbies and their chat: login, create / join / leave
a lobby, choose a role, get ready, the creator removing a player, send a
message. (Game commands: lib/game_events.py.)"""
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass

from flask import current_app, request
from flask_socketio import emit, join_room, leave_room

import db as store
from classes import Player, Lobby
from lib.forms import free_text, read
from lib.game_logic import ROLES
from lib.locking import STATE_LOCK
from lib.payload import clean
from server_state import (players, lobbies, active_games, chat_history, cookie_player, store_lobby,
                          emit_lobbies, room_payload, sids_of, watchers, emit_presence)

# Limits for what players send
LOBBY_NAME_MAX = 40
EPIDEMIC_CHOICES = (4, 5, 6)              # Intro, Standard, Heroic
PLAYER_COUNTS = (2, 3, 4)
CHAT_MAX = 200                            # characters per message
CHAT_RATE = (5, 10)                       # at most 5 messages per 10 seconds
_chat_times = defaultdict(deque)          # player id -> times of their last messages


SEEN_EVERY = 5 * 60                       # seconds: last_seen of the players here (db.lost_name)
LEAVE_GRACE = 15                          # seconds: a closed connection back by then keeps its place
RESTART_GRACE = 120                       # the same, after the server restarted


@dataclass
class NewRoom:
    name: str | None = free_text()
    difficulty: int | None = None
    max_player: int | None = None
    multi_role: bool = False
    private: bool = False
    tutorial: bool = False
    unlimited_undo: bool = False


@dataclass
class ChooseRole:
    role: str | None = None             # nothing: random


@dataclass
class SetReady:
    ready: bool = False


@dataclass
class ChatMessage:
    text: str | None = free_text(longest=None)


def _data(data):
    """A handler's payload as a dict (a client may send nothing, or junk)."""
    return clean(data)


def _chat_error(msg):
    """The room page shows "game_error"; older clients listen for "error"."""
    emit("game_error", {"msg": msg})
    emit("error", {"msg": msg})


def _remove_member(lobby, player_id):
    """Take a player out of a waiting room (the creator's place passes on)."""
    lobby.members.remove(player_id)
    lobby.roles.pop(player_id, None)
    if player_id in lobby.ready:
        lobby.ready.remove(player_id)
    if player_id == lobby.creator_id and lobby.members:
        lobby.creator_id = lobby.members[0]
        if lobby.creator_id in lobby.ready:
            lobby.ready.remove(lobby.creator_id)


def refresh_last_seen():
    """Everyone connected is here now: so a crash can't make them look away
    for longer than SEEN_EVERY."""
    store.mark_seen({p.player_id for p in players.values()})


def keep_last_seen(app, socketio):
    """In the background: refresh_last_seen every SEEN_EVERY."""
    def loop():
        while True:
            socketio.sleep(SEEN_EVERY)
            with app.app_context(), STATE_LOCK:
                try:
                    refresh_last_seen()
                except Exception as e:          # try again next time
                    store.db.session.rollback()
                    print(f"[db] saving last_seen failed: {e}")
    socketio.start_background_task(loop)


def _in_started_game(player_id):
    return any(player_id in {p["id"] for p in game["game_state"]["players"]}
               for game in active_games.values())


def forget_absent_players(app, socketio):
    """After a restart the waiting rooms are back, but their players only if
    they reconnect: the others leave (nobody would see them, and the game
    couldn't start). Call once, after the rooms are restored."""
    absent = {pid for lobby_id, lobby in lobbies.items() if lobby_id not in active_games
              for pid in lobby.members or [lobby.creator_id]}

    def later():
        socketio.sleep(RESTART_GRACE)
        with app.app_context(), STATE_LOCK:
            for player_id in absent:
                if not sids_of(player_id):
                    register_lobby_events.leave_waiting_rooms(player_id)
    if absent:
        socketio.start_background_task(later)


def register_lobby_events(socketio):
    def _login_from_cookie():
        """Register this socket for the player of the handshake's session cookie.
        (The client reconnects the socket after logging in over HTTP, so the
        new handshake carries the cookie.)"""
        stored = cookie_player()
        if stored is None:
            return None
        players[request.sid] = Player(stored.id, stored.name, request.sid)
        emit("logged_in", stored.to_dict())
        print(f"[login] {stored.name} ({stored.id})")
        return stored

    @socketio.on("connect")
    def on_connect(auth=None):
        stored = _login_from_cookie()
        if stored is None:
            return
        suggestion = store.lost_name(stored, _in_started_game(stored.id))
        if suggestion:
            emit("name_taken", {"msg": "Your name was taken while you were away: choose a new one. "
                                       "Your games and statistics are saved", "suggestion": suggestion})
        store.mark_seen({stored.id})

    @socketio.on("login")
    def on_login(data=None):
        if _login_from_cookie() is None:
            emit("error", {"msg": "Not logged in: POST /login first"})

    @socketio.on("create_lobby")
    def on_create_lobby(data=None):
        wanted = read(NewRoom, _data(data))
        admin_player = players.get(request.sid)
        if not admin_player:
            emit("error", {"msg": "Not logged in"})
            return

        lobby_name = (wanted.name or "").strip()

        if not lobby_name:
            emit("error", {"msg": "Lobby name required"})
            return
        if len(lobby_name) > LOBBY_NAME_MAX:
            emit("error", {"msg": f"Lobby name: at most {LOBBY_NAME_MAX} characters"})
            return
        if wanted.difficulty not in EPIDEMIC_CHOICES:
            emit("error", {"msg": "Epidemic cards: 4, 5 or 6"})
            return
        if wanted.max_player not in PLAYER_COUNTS:
            emit("error", {"msg": "Players: 2 to 4"})
            return

        lobby_id = str(uuid.uuid4())
        lobby = Lobby(
            lobby_id,
            lobby_name,
            admin_player.player_id,
            admin_player.name,
            [],
            wanted.difficulty,
            wanted.max_player,
            wanted.multi_role,
            private=wanted.private,
            tutorial=wanted.tutorial,
            unlimited_undo=wanted.unlimited_undo,
        )
        lobbies[lobby_id] = lobby
        store_lobby(lobby_id)
        emit_lobbies(socketio)
        emit("lobby_created", {"id": lobby_id, "name": lobby_name})
        print(f"[create_lobby] {lobby_name} by {admin_player.name}")

    @socketio.on("join_lobby")
    def on_join_lobby(data=None):
        data = _data(data)
        player = players.get(request.sid)
        lobby_id = data.get("lobby_id")
        if not player or lobby_id not in lobbies:
            emit("error", {"msg": "Invalid lobby or user"})
            return

        lobby = lobbies[lobby_id]
        if player.player_id in lobby.banned:
            emit("error", {"msg": "The host removed you from this room"})
            return
        if player.player_id not in lobby.members:
            if lobby_id in active_games:
                emit("error", {"msg": "This game has already started"})
                return
            if len(lobby.members) >= int(lobby.max_num_players or 4):
                emit("error", {"msg": "This lobby is full"})
                return
            lobby.members.append(player.player_id)
            store_lobby(lobby_id)

        join_room(lobby_id)
        emit("chat_history", {"lobby_id": lobby_id, "messages": list(chat_history[lobby_id])})
        socketio.emit("room_state", room_payload(lobby_id), to=lobby_id)
        emit_lobbies(socketio)
        print(f"[join_lobby] {player.name} joined {lobby.name}")

    @socketio.on("leave_lobby")
    def on_leave_lobby(data=None):
        data = _data(data)
        player = players.get(request.sid)
        lobby_id = data.get("lobby_id")
        if not player or lobby_id not in lobbies:
            return

        lobby = lobbies[lobby_id]
        if lobby_id in active_games:      # leaving a game's page: the seat stays
            leave_room(lobby_id)
            return
        leave_room(lobby_id)
        if player.player_id in lobby.members:
            _remove_member(lobby, player.player_id)
        elif lobby.members or player.player_id != lobby.creator_id:
            return          # not in it (an empty room is its creator's: they may be on their way in)
        if not lobby.members:
            del lobbies[lobby_id]
        store_lobby(lobby_id)
        if lobby.members:
            socketio.emit("room_state", room_payload(lobby_id), to=lobby_id)

        emit_lobbies(socketio)
        print(f"[leave_lobby] {player.name} left {lobby.name}")

    @socketio.on("choose_role")
    def on_choose_role(data=None):
        data = _data(data)
        """{lobby_id, role}: pick a role before the game starts ("" = random).
        Without the lobby's multi_role option two players can't share a role."""
        player = players.get(request.sid)
        lobby_id = data.get("lobby_id")
        role = read(ChooseRole, data).role or ""
        if not player or lobby_id not in lobbies:
            emit("game_error", {"msg": "Invalid lobby or user"})
            return
        lobby = lobbies[lobby_id]
        if lobby_id in active_games:
            emit("game_error", {"msg": "The game has already started"})
            return
        if player.player_id not in lobby.members:
            emit("game_error", {"msg": "You are not in this lobby"})
            return
        if role and role not in ROLES:
            emit("game_error", {"msg": f"Unknown role: {role}"})
            return
        if role and not lobby.multi_role:
            taken_by = next((pid for pid, r in lobby.roles.items()
                             if r == role and pid != player.player_id), None)
            if taken_by:
                emit("game_error", {"msg": f"{role} is already taken"})
                return

        lobby.roles[player.player_id] = role
        store_lobby(lobby_id)
        socketio.emit("room_state", room_payload(lobby_id), to=lobby_id)

    @socketio.on("set_ready")
    def on_set_ready(data=None):
        """{lobby_id, ready}: a member (not the creator) is ready to start."""
        player = players.get(request.sid)
        data = _data(data)
        ready = read(SetReady, data).ready
        lobby = lobbies.get(data.get("lobby_id"))
        if not player or lobby is None or lobby.lobby_id in active_games:
            return
        if player.player_id not in lobby.members or player.player_id == lobby.creator_id:
            return
        if ready and player.player_id not in lobby.ready:
            lobby.ready.append(player.player_id)
        elif not ready and player.player_id in lobby.ready:
            lobby.ready.remove(player.player_id)
        store_lobby(lobby.lobby_id)
        socketio.emit("room_state", room_payload(lobby.lobby_id), to=lobby.lobby_id)

    @socketio.on("kick_player")
    def on_kick_player(data=None):
        """{lobby_id, player_id}: the creator removes a player from a waiting
        room; they can't join it again."""
        player = players.get(request.sid)
        data = _data(data)
        lobby = lobbies.get(data.get("lobby_id"))
        target = data.get("player_id")
        if not player or lobby is None:
            return
        if player.player_id != lobby.creator_id:
            emit("game_error", {"msg": "Only the host can remove players"})
            return
        if lobby.lobby_id in active_games or target not in lobby.members or target == player.player_id:
            emit("game_error", {"msg": "You can't remove that player"})
            return
        _remove_member(lobby, target)
        lobby.banned.append(target)
        store_lobby(lobby.lobby_id)
        for sid in sids_of(target):
            leave_room(lobby.lobby_id, sid=sid)
            socketio.emit("kicked", {"lobby_id": lobby.lobby_id, "name": lobby.name}, to=sid)
        socketio.emit("room_state", room_payload(lobby.lobby_id), to=lobby.lobby_id)
        emit_lobbies(socketio)
        print(f"[kick] {player.name} removed {target} from {lobby.name}")

    @socketio.on("send_message")
    def on_message(data=None):
        data = _data(data)
        player = players.get(request.sid)
        lobby_id = data.get("lobby_id")
        message_text = (read(ChatMessage, data).text or "").strip()
        if not player or lobby_id not in lobbies or not message_text:
            return
        watching = lobby_id in active_games and request.sid in watchers[lobby_id]
        if player.player_id not in lobbies[lobby_id].members and not watching:
            _chat_error("You are not in this lobby")
            return
        if len(message_text) > CHAT_MAX:
            _chat_error(f"Messages: at most {CHAT_MAX} characters")
            return
        recent = _chat_times[player.player_id]
        now = time.monotonic()
        while recent and now - recent[0] > CHAT_RATE[1]:
            recent.popleft()
        if len(recent) >= CHAT_RATE[0]:
            _chat_error("Slow down: too many messages")
            return
        recent.append(now)

        message = {
            "user_id": player.player_id,
            "user_name": player.name + ("" if player.player_id in lobbies[lobby_id].members else " (watching)"),
            "text": message_text,
            "time": time.time(),
        }
        chat_history[lobby_id].append(message)
        emit("new_message", {**message, "lobby_id": lobby_id}, to=lobby_id)

    @socketio.on("disconnect")
    def on_disconnect(reason=None):
        player = players.pop(request.sid, None)
        had_open = [lobby_id for lobby_id, sockets in watchers.items() if sockets.pop(request.sid, None) is not None]
        if player:
            print(f"[disconnect] {player.name}")
            _leave_later(player)
            store.mark_seen({player.player_id})
        for lobby_id in had_open:           # (last: whatever fails here, they are gone)
            emit_presence(socketio, lobby_id)

    def _leave_later(player):
        # Their waiting rooms: only if they don't come back (a page refresh
        # reconnects within a second or two, and keeps them in, as host too).
        app = current_app._get_current_object()

        def later():
            socketio.sleep(LEAVE_GRACE)
            with app.app_context(), STATE_LOCK:
                if not sids_of(player.player_id):
                    _leave_waiting_rooms(player.player_id)
        socketio.start_background_task(later)

    def _leave_waiting_rooms(player_id):
        """A player gone for good: out of every waiting room (a room left
        empty goes, also one they created and never joined)."""
        to_delete, changed = [], []
        for lobby_id, lobby in lobbies.items():
            if lobby_id in active_games:
                continue  # a running game keeps its players; they can reconnect
            if player_id in lobby.members:
                _remove_member(lobby, player_id)
                changed.append(lobby_id)
                if not lobby.members:
                    to_delete.append(lobby_id)
                else:
                    socketio.emit("room_state", room_payload(lobby_id), to=lobby_id)
            elif not lobby.members and lobby.creator_id == player_id:
                changed.append(lobby_id)
                to_delete.append(lobby_id)

        for lobby_id in to_delete:
            del lobbies[lobby_id]
        for lobby_id in changed:      # (includes the deleted ones)
            store_lobby(lobby_id)
        if changed:
            emit_lobbies(socketio)

    register_lobby_events.leave_waiting_rooms = _leave_waiting_rooms     # (forget_absent_players, tests)
