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
        print(f"[db] could not store lobby {lobby_id}: {e}")


def lobbies_payload():
    result = []
    for lobby in lobbies.values():
        lobby_dict = asdict(lobby)
        creator = next(
            (player for player in players.values() if player.player_id == lobby.creator_id),
            None,
        )
        lobby_dict["creator_name"] = creator.name if creator else None
        lobby_dict["started"] = lobby.lobby_id in active_games
        result.append(lobby_dict)
    return result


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
    }
