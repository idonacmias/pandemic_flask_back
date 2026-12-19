"""Socket.IO events that perform in-game actions.

Every game event receives {"lobby_id": ..., ...} and, when it succeeds,
sends the lobby's room what changed: "game_patch" {lobby_id, base, version,
changes} (see games.broadcast_update); join_game sends the whole game as
"game_update" {..., version}. Never the secrets (the order of both draw piles
and the seed: see games.public_game).  When the move
is illegal only the sender gets {"msg": reason} on "game_error" (and on "error",
for older clients).  When the game ends "game_over" is broadcast too.

Events (payload fields besides lobby_id):
  start_game                creator only
  join_game                 re-join the socket room after a page refresh
  move_player               city, move_type?, pawn_id? (Dispatcher), card? (Ops Expert)
  build_research_station    remove_city? (when all 6 are built)
  treat_disease             color?
  share_knowledge           player_id, card?, direction ("give" | "take")
  discover_cure             color?, cards? (list of city names)
  answer_request            accept (bool)  (the player the Dispatcher wants to move;
                                            the Dispatcher can withdraw with accept=false)
  take_event                card          (Contingency Planner)
  pass_turn                 -             (skip the remaining actions)
  continue_drawing          -             (after the event window between two epidemics)
  infect_cities             -             (end of turn)
  discard_card              card          (hand limit)
  undo                      -             (take back your last action, or with the room's
                                           unlimited_undo anyone's: see lib/undo.py)
  forecast_peek             -             (answered only to the asker with "forecast_cards": the
                                           top 6 infection cards; after playing Forecast)
  arrange_forecast          order         (their new order: the game waits for it)
  play_event                card, city?, pawn_id?, infection_card?, remove_city?
                            (only in the action phase, or between two epidemics drawn in a row)

Any command (and undo / forecast_peek) may carry as_player: a player of the
game who doesn't have it open - another player plays for them ("covering").

Who is there (sent to the room as "presence", see server_state.presence_payload):
  join_game / leave_game    open / close the game page (anyone may watch, unless
                            removed or the door is closed: "game_closed" {msg})
  remove_watcher            player_id: a player throws someone watching out, for
                            good (of this game)
  set_door                  closed: a player closes the game to watchers (those
                            here leave) or opens it. Private games start closed
  open_seat                 player_id: a player offers an absent player's seat
  close_seat                player_id: ... and takes the offer back
  take_seat                 player_id: someone not in the game takes an offered
                            seat (a recorded command: rules.take_seat)
  rematch                   a player of a finished game opens a new room with
                            the same settings; the others get its id
"""
import copy
import uuid
from dataclasses import dataclass

from flask import request
from flask_socketio import emit, join_room, leave_room

import db as store
from classes import Lobby
from games import load_game, record_change, broadcast_update, full_update
from server_state import (players, lobbies, active_games, undo_stacks, chat_history, watchers,
                          open_seats, rematches, is_online, sids_of, emit_presence,
                          game_player_ids, why_not_see,
                          store_lobby, emit_lobbies)

from . import door
from .forms import read, saved
from .game_actions import MOVES, SEAT_EVENTS, read_move, run_action
from .payload import clean
from . import game_logic as rules
from .game_logic import IllegalMove


@dataclass
class Door:
    closed: bool = False


def _error(msg):
    emit("game_error", {"msg": msg})
    emit("error", {"msg": msg})


def _acting_for(state, lobby_id, player, data):
    """(player id, name) the command is for: the sender, or with as_player an
    absent player of the game the sender covers for. Raises IllegalMove."""
    ids = {p["id"]: p["name"] for p in state["players"]}
    if player.player_id not in ids:
        raise IllegalMove("You are not in this game")
    target = data.get("as_player")
    if not target or target == player.player_id:
        return player.player_id, player.name
    if target not in ids:
        raise IllegalMove("No such player in this game")
    if is_online(lobby_id, target):
        raise IllegalMove(f"{ids[target]} is here: they play for themselves")
    return target, ids[target]


def register_game_events(socketio):

    def game_event(name):
        """Register the socket event `name`: run the command, record the change
        (event sourcing), broadcast the new state. An IllegalMove goes back to
        the caller only and changes nothing."""
        @socketio.on(name)
        def handler(data=None):
            data = clean(data)
            player = players.get(request.sid)
            lobby_id = data.get("lobby_id")
            game = active_games.get(lobby_id)
            if not player or game is None:
                _error("Invalid game or user")
                return
            state = game["game_state"]
            try:
                acting_id, _ = _acting_for(state, lobby_id, player, data)
                payload = saved(read_move(name, data))       # (played as it is saved)
            except IllegalMove as e:
                _error(str(e))
                return

            was_playing = state["status"] == "playing"
            before = copy.deepcopy(state)
            if acting_id != player.player_id:
                payload["covered_by"] = player.player_id     # (only a note: the rules ignore it)
            try:
                run_action(state, name, acting_id, payload)
            except IllegalMove as e:
                _error(str(e))
                return
            except Exception:        # a bug: the game goes back to how it was, nothing is recorded
                game["game_state"] = before
                _sync_player_objects(before)
                door.report(f"move {name}")
                _error("Something went wrong: that move was not made")
                return

            print(f"[{name}] {player.name}: {state['log'][0] if state['log'] else ''}")
            _sync_player_objects(state)
            record_change(game, name, acting_id, payload, before)
            undo_stacks.record(lobby_id, game["seq"], name, acting_id, payload, before, state,
                               unlimited=bool(game.get("unlimited_undo")))
            broadcast_update(socketio, game)
            if was_playing and state["status"] != "playing":
                socketio.emit("game_over", {"status": state["status"],
                                            "result": state["result"]}, to=lobby_id)
        return handler

    # ── Lobby -> game ────────────────────────────────────────────────────────

    @socketio.on("start_game")
    def start_game(data=None):
        data = clean(data)
        lobby_id = data.get("lobby_id")
        player = players.get(request.sid)
        if lobby_id not in lobbies or not player:
            _error("Invalid lobby")
            return
        lobby = lobbies[lobby_id]
        if lobby_id not in active_games:
            if player.player_id != lobby.creator_id:
                _error("Only the lobby creator can start the game")
                return
            if len(lobby.members) > 4:
                _error("Pandemic is for 2 to 4 players")
                return
            waiting_for = [pid for pid in lobby.members if pid != lobby.creator_id and pid not in lobby.ready]
            if waiting_for:
                _error("Not everyone is ready: " + ", ".join(store.player_name(pid) for pid in waiting_for))
                return
            # Ready, but their connection just closed (a page refresh): they
            # keep their place for a moment, so don't start without them.
            away = [pid for pid in lobby.members if not sids_of(pid)]
            if away:
                _error("Waiting for someone to come back: " + ", ".join(store.player_name(pid) for pid in away))
                return

        try:
            game = load_game(lobby_id)
        except IllegalMove as e:
            _error(str(e))
            return
        if game is None:
            _error("Could not load game")
            return

        emit("switch_page", {"lobby_id": lobby_id}, to=lobby_id)
        emit("game_update", full_update(game), to=lobby_id)

    @socketio.on("join_game")
    def join_game(data=None):
        data = clean(data)
        lobby_id = data.get("lobby_id")
        game = active_games.get(lobby_id)
        player = players.get(request.sid)
        if game is None or not player:
            _error("Game not found")
            return
        why = why_not_see(lobby_id, player.player_id)
        if why is not None:
            emit("game_closed", {"lobby_id": lobby_id, "msg": why})
            return
        join_room(lobby_id)
        watchers[lobby_id][request.sid] = player.player_id
        if player.player_id in open_seats[lobby_id]:     # they're back: their seat isn't free
            open_seats[lobby_id].remove(player.player_id)
        emit("game_update", full_update(game))
        emit("chat_history", {"lobby_id": lobby_id, "messages": list(chat_history[lobby_id])})
        emit_presence(socketio, lobby_id)

    @socketio.on("leave_game")
    def leave_game(data=None):
        lobby_id = clean(data).get("lobby_id")
        if watchers.get(lobby_id, {}).pop(request.sid, None) is not None:
            leave_room(lobby_id)
            emit_presence(socketio, lobby_id)

    def _send_out(lobby_id, player_ids):
        """Close the game page of these people, who are watching."""
        for sid, player_id in list(watchers[lobby_id].items()):
            if player_id in player_ids:
                del watchers[lobby_id][sid]
                leave_room(lobby_id, sid=sid)
                socketio.emit("game_closed", {"lobby_id": lobby_id, "msg": why_not_see(lobby_id, player_id)}, to=sid)

    def _keep_door(lobby_id):
        """Who may come in, as it is now: for after a restart, and the lists."""
        lobby = lobbies[lobby_id]
        settings = {"banned": list(lobby.banned), "closed": lobby.closed}
        active_games[lobby_id].update(settings)
        try:
            store.update_lobby(lobby_id, **settings)
        except Exception as e:      # it holds until the server restarts
            store.db.session.rollback()
            print(f"[db] could not store who may watch {lobby_id}: {e}")
        emit_presence(socketio, lobby_id)
        emit_lobbies(socketio)

    def _door_keeper(lobby_id):
        """The player asking, if they play in this game; else None (they are told)."""
        player = players.get(request.sid)
        if lobby_id not in active_games or lobby_id not in lobbies or not player:
            return _error("Game not found")
        if player.player_id not in game_player_ids(lobby_id):
            return _error("You can't do that")
        return player

    @socketio.on("remove_watcher")
    def remove_watcher(data=None):
        data = clean(data)
        lobby_id, target = data.get("lobby_id"), data.get("player_id")
        player = _door_keeper(lobby_id)
        if player is None:
            return
        if target in game_player_ids(lobby_id) or target not in watchers[lobby_id].values():
            return _error("You can't remove that player")
        lobbies[lobby_id].banned.append(target)
        _send_out(lobby_id, {target})
        _keep_door(lobby_id)
        print(f"[remove_watcher] {player.name} removed {target} from {lobbies[lobby_id].name}")

    @socketio.on("set_door")
    def set_door(data=None):
        wanted, lobby_id = read(Door, clean(data)), clean(data).get("lobby_id")
        player = _door_keeper(lobby_id)
        if player is None:
            return
        lobby = lobbies[lobby_id]
        lobby.closed = wanted.closed
        if lobby.closed:
            _send_out(lobby_id, set(watchers[lobby_id].values()) - set(game_player_ids(lobby_id)))
        _keep_door(lobby_id)
        print(f"[set_door] {player.name}: {lobby.name} is {'closed' if lobby.closed else 'open'} to watchers")

    def _seat_change(data, opening):
        lobby_id = clean(data).get("lobby_id")
        game = active_games.get(lobby_id)
        player = players.get(request.sid)
        seat = clean(data).get("player_id")
        if game is None or not player:
            return _error("Game not found")
        ids = [p["id"] for p in game["game_state"]["players"]]
        if player.player_id not in ids or seat not in ids or seat == player.player_id:
            return _error("You can't do that")
        if opening:
            if is_online(lobby_id, seat):
                return _error("That player is here")
            if seat not in open_seats[lobby_id]:
                open_seats[lobby_id].append(seat)
        elif seat in open_seats[lobby_id]:
            open_seats[lobby_id].remove(seat)
        emit_presence(socketio, lobby_id)

    socketio.on("open_seat")(lambda data=None: _seat_change(data, True))
    socketio.on("close_seat")(lambda data=None: _seat_change(data, False))

    @socketio.on("take_seat")
    def take_seat(data=None):
        """Someone watching takes an offered seat: they play on from there."""
        data = clean(data)
        lobby_id = data.get("lobby_id")
        game = active_games.get(lobby_id)
        player = players.get(request.sid)
        seat = data.get("player_id")
        if game is None or not player:
            return _error("Game not found")
        if why_not_see(lobby_id, player.player_id) is not None:
            return _error("You can't do that")
        if seat not in open_seats[lobby_id] or is_online(lobby_id, seat):
            return _error("That seat isn't free")
        state = game["game_state"]
        before = copy.deepcopy(state)
        payload = {"seat": seat, "name": player.name}
        try:
            run_action(state, "take_seat", player.player_id, payload)
        except IllegalMove as e:
            return _error(str(e))
        except Exception:            # a bug: as in game_event
            game["game_state"] = before
            door.report("move take_seat")
            return _error("Something went wrong: the seat was not taken")
        open_seats[lobby_id].remove(seat)
        lobby = lobbies.get(lobby_id)
        for members in (game.get("members"), lobby and lobby.members):
            if members is not None and seat in members:
                members[members.index(seat)] = player.player_id
        try:
            store.add_member(lobby_id, player.player_id)
        except Exception as e:      # the game goes on; only their game list misses it
            store.db.session.rollback()
            print(f"[db] could not add {player.name} to game {lobby_id}: {e}")
        _sync_player_objects(state)
        record_change(game, "take_seat", player.player_id, payload, before)
        undo_stacks.record(lobby_id, game["seq"], "take_seat", player.player_id, payload, before, state)
        print(f"[take_seat] {state['log'][0]}")
        broadcast_update(socketio, game)
        emit_presence(socketio, lobby_id)

    @socketio.on("rematch")
    def rematch(data=None):
        """A new room with the same settings; the game's room hears about it."""
        lobby_id = clean(data).get("lobby_id")
        game = active_games.get(lobby_id)
        player = players.get(request.sid)
        if game is None or not player:
            return _error("Game not found")
        if game["game_state"]["status"] == "playing":
            return _error("The game isn't over yet")
        if player.player_id not in [p["id"] for p in game["game_state"]["players"]]:
            return _error("Only the players can start a rematch")
        room = rematches.get(lobby_id)
        if room not in lobbies or room in active_games:      # none yet (or it has started)
            room = str(uuid.uuid4())
            lobbies[room] = Lobby(room, game["name"], player.player_id, player.name, [],
                                  game["difficulty"], game["max_num_players"], game["multi_role"],
                                  private=bool(game.get("private")), tutorial=bool(game.get("tutorial")),
                                  unlimited_undo=bool(game.get("unlimited_undo")),
                                  banned=list(game.get("banned") or []), closed=game.get("closed"))
            rematches[lobby_id] = room
            store_lobby(room)
            emit_lobbies(socketio)
            print(f"[rematch] {player.name}: {game['name']}")
        emit("rematch_room", {"lobby_id": lobby_id, "room": room})
        emit_presence(socketio, lobby_id)

    @socketio.on("undo")
    def on_undo(data=None):
        """Take back the last action (see lib/undo.py for what may be undone)."""
        data = clean(data)
        lobby_id = data.get("lobby_id")
        game = active_games.get(lobby_id)
        player = players.get(request.sid)
        if game is None or not player:
            _error("Game not found")
            return
        try:
            acting_id, acting_name = _acting_for(game["game_state"], lobby_id, player, data)
            entry, restored = undo_stacks.pop(lobby_id, acting_id, acting_name, game["game_state"])
        except IllegalMove as e:
            _error(str(e))
            return
        before = game["game_state"]
        game["game_state"] = restored
        _sync_player_objects(restored)
        record_change(game, "undo", acting_id, {"undoes": entry["seq"], **({"also": entry["also"]} if entry["also"] else {})}, before)
        print(f"[undo] {player.name}: {restored['log'][0]}")
        broadcast_update(socketio, game)

    @socketio.on("forecast_peek")
    def on_forecast_peek(data=None):
        """Only to the player who has just played Forecast: the top 6 infection cards."""
        data = clean(data)
        game = active_games.get(data.get("lobby_id"))
        player = players.get(request.sid)
        if game is None or not player:
            _error("Game not found")
            return
        try:
            acting_id, _ = _acting_for(game["game_state"], data.get("lobby_id"), player, data)
            cards = rules.forecast_peek(game["game_state"], acting_id)
        except IllegalMove as e:
            _error(str(e))
            return
        emit("forecast_cards", {"cards": cards})

    # ── Every game command (see lib/game_actions.MOVES) ───────────────────
    for event_name in MOVES:
        if event_name not in SEAT_EVENTS:
            game_event(event_name)


def _sync_player_objects(state):
    """Keep the lobby's Player objects (role/city/hand) in step with the game."""
    lookup = {p.player_id: p for p in players.values()}
    for game_player in state["players"]:
        player = lookup.get(game_player["id"])
        if player:
            player.role = game_player["role"]
            player.city = game_player["city"]
            player.hand = game_player["hand"]
