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
  undo                      -             (take back your last action, see lib/undo.py)
  forecast_peek             -             (answered only to the asker with "forecast_cards":
                                           the top 6 infection cards; needs the Forecast card)
  play_event                card, city?, pawn_id?, infection_card?, order?, remove_city?
                            (only in the action phase, or between two epidemics drawn in a row)
"""
import copy

from flask import request
from flask_socketio import emit, join_room

from games import load_game, record_change, broadcast_update, full_update
from server_state import players, lobbies, active_games, undo_stacks, chat_history

from .game_actions import HANDLERS, run_action
from . import game_logic as rules
from .game_logic import IllegalMove


def _error(msg):
    emit("game_error", {"msg": msg})
    emit("error", {"msg": msg})


def register_game_events(socketio):

    def game_event(name):
        """Register the socket event `name`: run the command, record the change
        (event sourcing), broadcast the new state. An IllegalMove goes back to
        the caller only and changes nothing."""
        @socketio.on(name)
        def handler(data=None):
            data = data or {}
            player = players.get(request.sid)
            lobby_id = data.get("lobby_id")
            game = active_games.get(lobby_id)
            if not player or game is None:
                _error("Invalid game or user")
                return
            state = game["game_state"]
            if not any(p["id"] == player.player_id for p in state["players"]):
                _error("You are not in this game")
                return

            was_playing = state["status"] == "playing"
            before = copy.deepcopy(state)
            payload = {k: v for k, v in data.items() if k != "lobby_id"}
            try:
                run_action(state, name, player.player_id, payload)
            except IllegalMove as e:
                _error(str(e))
                return

            print(f"[{name}] {player.name}: {state['log'][0] if state['log'] else ''}")
            _sync_player_objects(state)
            record_change(game, name, player.player_id, payload, before)
            undo_stacks.record(lobby_id, game["seq"], name, player.player_id, payload, before, state)
            broadcast_update(socketio, game)
            if was_playing and state["status"] != "playing":
                socketio.emit("game_over", {"status": state["status"],
                                            "result": state["result"]}, to=lobby_id)
        return handler

    # ── Lobby -> game ────────────────────────────────────────────────────────

    @socketio.on("start_game")
    def start_game(data=None):
        data = data or {}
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
        data = data or {}
        lobby_id = data.get("lobby_id")
        game = active_games.get(lobby_id)
        player = players.get(request.sid)
        if game is None or not player:
            _error("Game not found")
            return
        join_room(lobby_id)
        emit("game_update", full_update(game))
        emit("chat_history", {"lobby_id": lobby_id, "messages": list(chat_history[lobby_id])})

    @socketio.on("undo")
    def on_undo(data=None):
        """Take back the last action (see lib/undo.py for what may be undone)."""
        data = data or {}
        lobby_id = data.get("lobby_id")
        game = active_games.get(lobby_id)
        player = players.get(request.sid)
        if game is None or not player:
            _error("Game not found")
            return
        try:
            entry, restored = undo_stacks.pop(lobby_id, player.player_id, player.name)
        except IllegalMove as e:
            _error(str(e))
            return
        before = game["game_state"]
        game["game_state"] = restored
        _sync_player_objects(restored)
        record_change(game, "undo", player.player_id, {"undoes": entry["seq"]}, before)
        print(f"[undo] {player.name}: {restored['log'][0]}")
        broadcast_update(socketio, game)

    @socketio.on("forecast_peek")
    def on_forecast_peek(data=None):
        """Only to the asking player, holding Forecast: the top 6 infection cards."""
        data = data or {}
        game = active_games.get(data.get("lobby_id"))
        player = players.get(request.sid)
        if game is None or not player:
            _error("Game not found")
            return
        try:
            cards = rules.forecast_peek(game["game_state"], player.player_id)
        except IllegalMove as e:
            _error(str(e))
            return
        emit("forecast_cards", {"cards": cards})

    # ── Every game command (see lib/game_actions.HANDLERS) ───────────────────
    for event_name in HANDLERS:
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
