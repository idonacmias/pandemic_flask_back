"""The server's shared in-memory state, and small helpers around it.

players       Socket.IO session id -> Player (connected players)
lobbies       lobby id -> Lobby (waiting rooms and started games)
active_games  lobby id -> game dict {lobby fields..., game_state, seq}
undo_stacks   what can be undone, per game (lib/undo.py)
chat_history  the last messages of each room (memory only)

Every socket handler runs under lib/locking.STATE_LOCK, so these are only
changed by one handler at a time.
"""
from collections import defaultdict, deque
from dataclasses import asdict

from flask import request

import db as store
from lib import alerts, limits
from lib.capacity import same_home
from lib.game_logic import ROLES
from lib.undo import UndoStacks

# In-memory application state.
# players is keyed by Socket.IO session id (request.sid).
players = {}
lobbies = {}
active_games = {}
undo_stacks = UndoStacks()      # see lib/undo.py

CHAT_KEEP = 50
chat_history = defaultdict(lambda: deque(maxlen=CHAT_KEEP))   # lobby id -> last messages (memory only)


def cookie_player():
    """The PlayerModel of the request's session cookie, or None."""
    return store.player_by_token(request.cookies.get(store.SESSION_COOKIE))


def store_lobby(lobby_id):
    """Keep the stored copy of a waiting lobby in step (it survives a restart);
    a lobby that was removed or has started its game is no longer stored."""
    try:
        if lobby_id in lobbies and lobby_id not in active_games:
            store.save_waiting_lobby(asdict(lobbies[lobby_id]))
        else:
            store.delete_waiting_lobby(lobby_id)
    except Exception as e:       # the lobby still works, it just won't survive a restart
        store.db.session.rollback()
        alerts.report("a waiting room could not be stored", e)


def why_no_new_room(player_id):
    """Counts a new room of this player (lib/limits.py): None, or why not."""
    waiting = sum(lobby.creator_id == player_id and lobby_id not in active_games for lobby_id, lobby in lobbies.items())
    return limits.take_room(player_id, same_home(request.remote_addr), waiting)


def visible_to(lobby, player_id):
    """Private lobbies are listed only for their members (and their creator,
    who joins right after creating it)."""
    return not lobby.private or player_id in lobby.members or player_id == lobby.creator_id


def lobbies_payload(player_id=None):
    """The lobby list as `player_id` may see it."""
    result = []
    for lobby in lobbies.values():
        if not visible_to(lobby, player_id):
            continue
        lobby_dict = asdict(lobby)
        lobby_dict.pop("banned", None)
        creator = next(
            (player for player in players.values() if player.player_id == lobby.creator_id),
            None,
        )
        lobby_dict["creator_name"] = creator.name if creator else None
        lobby_dict["started"] = lobby.lobby_id in active_games
        # may this player open the running game (to play, or to watch)?
        lobby_dict["can_enter"] = lobby_dict["started"] and why_not_see(lobby.lobby_id, player_id) is None
        result.append(lobby_dict)
    return result


def emit_lobbies(socketio):
    """Send every connected player the lobby list they may see."""
    for sid, player in list(players.items()):
        socketio.emit("lobbies_updated", lobbies_payload(player.player_id), to=sid)


def sids_of(player_id):
    return [sid for sid, p in players.items() if p.player_id == player_id]


def room_payload(lobby_id):
    lobby = lobbies[lobby_id]
    players_lookup = {player.player_id: player for player in players.values()}
    members_detail = []

    for player_id in lobby.members:
        player = players_lookup.get(player_id)
        if player:
            members_detail.append({
                "id": player.player_id,
                "name": player.name,
                "is_creator": player.player_id == lobby.creator_id,
                "role": lobby.roles.get(player_id) or None,
            })

    return {
        "id": lobby.lobby_id,
        "name": lobby.name,
        "creator_id": lobby.creator_id,
        "members": members_detail,
        "multi_role": bool(lobby.multi_role),
        "roles": list(ROLES),
        "private": bool(lobby.private),
        "tutorial": bool(lobby.tutorial),
        "unlimited_undo": bool(lobby.unlimited_undo),
        "ready": [pid for pid in lobby.ready if pid in lobby.members],
        "max_players": lobby.max_num_players,
        "started": lobby_id in active_games,
    }


# ── Who has a game open, seats offered to newcomers, rematches ──────────────
# (memory only: after a restart everyone simply opens the game again)
watchers = defaultdict(dict)    # lobby id -> {sid: player id} of sockets on the game page
open_seats = defaultdict(list)  # lobby id -> seats (player ids) a newcomer may take
rematches = {}                  # finished game's lobby id -> the new room's id


def is_closed(lobby):
    """Is the lobby's game closed to watchers? Private ones are, until the
    players open the door."""
    return bool(lobby.private if lobby.closed is None else lobby.closed)


def why_not_see(lobby_id, player_id):
    """Why this player may not see a running (or just finished) game, or None.
    Its players always may."""
    if player_id in game_player_ids(lobby_id):
        return None
    lobby = lobbies.get(lobby_id)
    if lobby is None or player_id is None:
        return "Game not found"
    if player_id in lobby.banned:
        return "The players removed you from this game"
    if is_closed(lobby):
        return "Only the players can see this game"
    return None


def game_player_ids(lobby_id):
    game = active_games.get(lobby_id)
    return [p["id"] for p in game["game_state"]["players"]] if game else []


def is_online(lobby_id, player_id):
    """Has the player this game open (in some tab)?"""
    return player_id in watchers[lobby_id].values()


def presence_payload(lobby_id):
    seats = game_player_ids(lobby_id)
    names = {p.player_id: p.name for p in players.values()}
    watching = sorted({(names.get(pid, "?"), pid) for pid in watchers[lobby_id].values() if pid not in seats})
    return {
        "lobby_id": lobby_id,
        "online": [pid for pid in seats if is_online(lobby_id, pid)],
        "spectators": [name for name, _ in watching],
        "watchers": [{"id": pid, "name": name} for name, pid in watching],
        "closed": lobby_id in lobbies and is_closed(lobbies[lobby_id]),
        "open_seats": [pid for pid in open_seats[lobby_id] if pid in seats],
        "rematch": rematches.get(lobby_id) if rematches.get(lobby_id) in lobbies else None,
    }


def emit_presence(socketio, lobby_id):
    socketio.emit("presence", presence_payload(lobby_id), to=lobby_id)


def sync_player_objects(state):
    """Keep the lobby's Player objects (role/city/hand) in step with the game."""
    lookup = {p.player_id: p for p in players.values()}
    for game_player in state["players"]:
        player = lookup.get(game_player["id"])
        if player:
            player.role = game_player["role"]
            player.city = game_player["city"]
            player.hand = game_player["hand"]
