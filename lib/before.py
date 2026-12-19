"""How a room was before an event, to put it back when the event fails
(lib/door.py).

What is in memory and what is saved must stay the same game, or a restart
brings back another one. So:
  * the event's move wasn't saved yet: everything goes back
  * it was saved already: the move stays, and what the event hadn't done yet
    is worked out again from the saved game
Either way the pages are sent everything afresh."""
import copy

from flask_socketio import emit

import db as store
import games
from server_state import (active_games, chat_history, emit_lobbies, emit_presence, lobbies, open_seats, rematches,
                          room_payload, store_lobby, sync_player_objects, undo_stacks, watchers)

TABLES = (watchers, open_seats, rematches, chat_history)        # what else is kept per room


class Before:
    def __init__(self, socketio, lobby_id):
        """lobby_id: the room the event is about (None: no room)."""
        self.socketio, self.lobby_id = socketio, lobby_id
        self.rooms, self.games = set(lobbies), set(active_games)
        self.lobby = copy.deepcopy(lobbies.get(lobby_id))
        self.game = active_games.get(lobby_id)
        self.game_was = copy.deepcopy(self.game)
        self.undo = undo_stacks.copy(lobby_id)
        self.tables = [copy.copy(table[lobby_id]) if lobby_id in table else None for table in TABLES]
        self.listening = self._listening()

    def _listening(self):
        """The sockets that get what is sent to the room."""
        return set(self.socketio.server.manager.rooms.get("/", {}).get(self.lobby_id, ()))

    def _move_was_saved(self):
        record = store.db.session.get(store.GameRecordModel, self.lobby_id) if self.lobby_id in active_games else None
        return record is not None and record.last_seq > (self.game_was["seq"] if self.game_was else -1)

    def put_back(self):
        """True if the event's move was saved, so it stays."""
        store.db.session.rollback()
        saved = self._move_was_saved()
        if saved:
            self._finish()
        else:
            self._undo()
        for new in set(lobbies) - self.rooms:           # a room the event was making
            del lobbies[new]
            store_lobby(new)
        self._send_afresh()
        return saved

    def _finish(self):
        game = active_games[self.lobby_id]
        record = store.db.session.get(store.GameRecordModel, self.lobby_id)
        undo_stacks.rebuild(self.lobby_id, store.game_history(record), bool(game.get("unlimited_undo")))
        sync_player_objects(game["game_state"])
        for player in game["game_state"]["players"]:    # (someone who took a seat)
            store.add_member(self.lobby_id, player["id"])
        store_lobby(self.lobby_id)

    def _undo(self):
        for new in set(active_games) - self.games:
            del active_games[new]
        if self.game is not None:
            door_changed = any(self.game.get(k) != self.game_was.get(k) for k in ("banned", "closed"))
            self.game.clear()
            self.game.update(self.game_was)
            active_games[self.lobby_id] = self.game
            sync_player_objects(self.game["game_state"])
            if door_changed:
                store.update_lobby(self.lobby_id, banned=self.game.get("banned"), closed=self.game.get("closed"))
        undo_stacks.put_back(self.lobby_id, self.undo)
        for table, was in zip(TABLES, self.tables):
            if was is None:
                table.pop(self.lobby_id, None)
            else:
                table[self.lobby_id] = was
        if self.lobby is not None:
            lobbies[self.lobby_id] = self.lobby
            store_lobby(self.lobby_id)
        server, now = self.socketio.server, self._listening()
        for sid in now - self.listening:
            server.leave_room(sid, self.lobby_id)
        for sid in self.listening - now:
            if server.manager.is_connected(sid, "/"):
                server.enter_room(sid, self.lobby_id)

    def _send_afresh(self):
        if self.lobby_id in active_games:
            if self.game is None:                       # it has just started
                emit("switch_page", {"lobby_id": self.lobby_id}, to=self.lobby_id)
            emit("game_update", games.full_update(active_games[self.lobby_id]), to=self.lobby_id)
            emit_presence(self.socketio, self.lobby_id)
        elif self.lobby_id in lobbies:
            emit("room_state", room_payload(self.lobby_id), to=self.lobby_id)
        emit_lobbies(self.socketio)
