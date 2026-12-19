"""Games: setting one up, recording every change (event sourcing, see
db.py), restoring them after a restart, and what the players are sent."""
import json
import os
import random
from dataclasses import asdict, fields

import db as store
from classes import Lobby
from lib.event_store import make_diff
from lib.game_logic import new_game_state, public_view, move_options
from server_state import (players, lobbies, active_games, undo_stacks, store_lobby, chat_history,
                          watchers, open_seats, rematches)

BACK_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_cities(file_name="new_cities"):
    with open(os.path.join(BACK_DIR, "files", f"{file_name}.json"), "r", encoding="utf-8") as file:
        return json.load(file)


# games whose last write failed: their next event stores a full snapshot, so the
# record can be rebuilt from there even with an event missing before it
_needs_snapshot = set()


def record_start(game, inputs):
    """Store a new game: event #0 = the setup inputs and the full state."""
    game["seq"] = 0
    try:
        store.start_game_record(game, inputs)
    except Exception as e:          # never lose the live game because of the DB
        store.db.session.rollback()
        _needs_snapshot.add(game["lobby_id"])
        print(f"[db] could not record game {game.get('lobby_id')}: {e}")


def record_change(game, event, player_id, data, before):
    """Store one command: what was asked + what it changed (a patch from `before`)."""
    seq = game.get("seq", 0) + 1
    game["seq"] = seq
    lobby_id = game["lobby_id"]
    changes = make_diff(before, game["game_state"])
    snapshot = (lobby_id in _needs_snapshot or seq % store.SNAPSHOT_EVERY == 0
                or game["game_state"]["status"] != "playing")    # finished games end on a snapshot
    try:
        try:
            store.add_game_event(game, seq, event, player_id, data, changes, snapshot)
        except LookupError:         # the setup was never stored: start the record here
            store.db.session.rollback()
            store.start_game_record(game, {"recovered_at": seq}, event="recovered")
            store.add_game_event(game, seq, event, player_id, data, changes, True)
        _needs_snapshot.discard(lobby_id)
    except Exception as e:
        store.db.session.rollback()
        _needs_snapshot.add(lobby_id)
        print(f"[db] could not record event #{seq} of game {lobby_id}: {e}")
        return
    if game["game_state"]["status"] != "playing":      # the game just ended
        try:
            store.save_game_stats(store.db.session.get(store.GameRecordModel, lobby_id))
        except Exception as e:      # the game is saved; its statistics can be redone (backfill)
            store.db.session.rollback()
            print(f"[db] could not save the statistics of game {lobby_id}: {e}")


CLEANUP_EVERY = 24 * 3600      # seconds


def cleanup_old_games():
    """Delete old games (db.cleanup_old_games) and forget the unfinished ones
    among them that are loaded. Call under STATE_LOCK, in an app context."""
    gone = store.cleanup_old_games()
    for lobby_id in gone:
        for table in (active_games, lobbies, chat_history, _sent, watchers, open_seats, rematches):
            table.pop(lobby_id, None)
        undo_stacks.forget(lobby_id)
    logins = store.cleanup_logins()
    if logins:
        print(f"[db] deleted {logins} expired login(s) and email link(s)")
    if gone:
        print(f"[db] deleted {len(gone)} old game(s); their statistics stay")
    return gone


def cleanup_every_day(app, socketio):
    """In the background: the cleanup once a day (the first one is at start)."""
    from lib.locking import STATE_LOCK

    def loop():
        while True:
            socketio.sleep(CLEANUP_EVERY)
            with app.app_context(), STATE_LOCK:
                try:
                    cleanup_old_games()
                except Exception as e:          # try again tomorrow
                    store.db.session.rollback()
                    print(f"[db] the cleanup of old games failed: {e}")
    socketio.start_background_task(loop)


def restore_games():
    """Rebuild the unfinished games (and their lobbies) after a restart."""
    imported = store.import_legacy_games()
    if imported:
        print(f"[db] imported {imported} game(s) saved by the old version")
    cleanup_old_games()                # before loading: no use restoring a game that goes
    lobby_fields = {f.name for f in fields(Lobby)}
    for game in store.unfinished_games():
        lobby_id = game["lobby_id"]
        # who plays now: the record has who started (a seat may have changed hands)
        game["members"] = [p["id"] for p in game["game_state"]["players"]]
        active_games[lobby_id] = game
        lobbies[lobby_id] = Lobby(**{k: v for k, v in game.items() if k in lobby_fields})
        try:            # what could be undone before the restart still can
            undo_stacks.rebuild(lobby_id, store.game_history(
                store.db.session.get(store.GameRecordModel, lobby_id)), bool(game.get("unlimited_undo")))
        except LookupError as e:
            print(f"[db] no undo history for {lobby_id}: {e}")
    print(f"[db] restored {len(active_games)} unfinished game(s)")
    added = store.backfill_game_stats()
    if added:
        print(f"[db] added the statistics of {added} finished game(s)")

    waiting = 0
    for data in store.waiting_lobbies():
        lobby_id = data.get("lobby_id")
        if lobby_id in active_games or lobby_id in lobbies:
            store.delete_waiting_lobby(lobby_id)     # its game started after all
            continue
        lobbies[lobby_id] = Lobby(**{k: v for k, v in data.items() if k in lobby_fields})
        waiting += 1
    print(f"[db] restored {waiting} waiting lobb{'y' if waiting == 1 else 'ies'}")


def public_game(game):
    """What is sent to the browsers: the game without its secrets (the order of
    the draw piles and the random seed). Always send this, never `game`."""
    state = game["game_state"]
    current = state["players"][state["current_player"]]["id"] if state.get("players") else None
    return {**{k: v for k, v in game.items() if k not in ("banned", "closed")}, "game_state": public_view(state),
            "undo": undo_stacks.public(game["lobby_id"]),
            # where the current player can move: the map highlights these
            "moves": move_options(state, current) if current else {}}


# ── What the browsers are sent: the full game once, then only the changes ────

# lobby id -> {"version": n, "doc": the last public game sent (a private copy)}
_sent = {}


def _public_copy(game):
    # public_view shares nested objects with the live state, which keeps
    # changing in place: keep a detached copy to diff the next one against
    return json.loads(json.dumps(public_game(game)))


def full_update(game):
    """The whole public game with its version: for a player (re)joining.
    Its version is the one the next patch will build on."""
    lobby_id = game["lobby_id"]
    sent = _sent.get(lobby_id)
    doc = _public_copy(game)
    if sent is None or sent["doc"] != doc:      # nothing sent yet, or changed since
        sent = _sent[lobby_id] = {"version": (sent["version"] + 1) if sent else 1, "doc": doc}
    return {**sent["doc"], "version": sent["version"]}


def broadcast_update(socketio, game):
    """Send everyone in the game's room what changed since the last message:
    "game_patch" {lobby_id, base, version, changes} (lib/event_store patch
    format; a browser holding version `base` applies it), or "game_update"
    with the full game if nothing was sent yet."""
    lobby_id = game["lobby_id"]
    sent = _sent.get(lobby_id)
    doc = _public_copy(game)
    if sent is None:
        _sent[lobby_id] = {"version": 1, "doc": doc}
        socketio.emit("game_update", {**doc, "version": 1}, to=lobby_id)
        return
    version = sent["version"] + 1
    changes = make_diff(sent["doc"], doc)
    _sent[lobby_id] = {"version": version, "doc": doc}
    socketio.emit("game_patch", {"lobby_id": lobby_id, "base": sent["version"], "version": version,
                                 "changes": changes}, to=lobby_id)


def get_game(lobby_id):
    """The running game of a lobby, or None if it was not started."""
    return active_games.get(lobby_id)


def load_game(lobby_id, file_name="new_cities"):
    """Return the lobby's game, creating (setting up) it on first call."""
    if lobby_id in active_games:
        return active_games[lobby_id]

    if lobby_id not in lobbies:
        print("error: lobby_id not in lobbies")
        return None

    lobby = lobbies[lobby_id]
    players_lookup = {player.player_id: player for player in players.values()}
    game_players = [
        {"id": player_id, "name": players_lookup[player_id].name,
         "role": lobby.roles.get(player_id) or None}
        for player_id in lobby.members
        if player_id in players_lookup
    ]

    # Everything the setup depends on, so tools/verify_games can redo it exactly.
    inputs = {
        "players": game_players,
        "epidemics": lobby.difficulty,
        "seed": random.randrange(2 ** 52),
        "cities_file": file_name,
    }
    game_state = new_game_state(_load_cities(file_name), [dict(p) for p in game_players],
                                lobby.difficulty, seed=inputs["seed"])

    # keep the Player objects in step with the roles that were dealt
    for game_player in game_state["players"]:
        player = players_lookup.get(game_player["id"])
        if player:
            player.role = game_player["role"]
            player.city = game_player["city"]
            player.hand = game_player["hand"]

    active_game = asdict(lobby)
    active_game["game_state"] = game_state
    active_games[lobby_id] = active_game
    record_start(active_game, inputs)
    store_lobby(lobby_id)          # waiting no more: the game record takes over
    return active_game
