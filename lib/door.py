"""The one place where a failing request or live message ends. The code inside
doesn't hide its errors: they come out here, where what was half done is put
back, the error is written down (report) and the player is told, without its
details.

  BadForm          the message itself can't be (lib/forms.py): told why
  anything else    a bug of ours: "Something went wrong"

(The game's moves have their own inside this one: lib/game_events.game_event.)"""
import copy
import os
import traceback

from flask import jsonify, request
from flask_socketio import emit
from werkzeug.exceptions import HTTPException

import db as store
from lib.forms import BadForm
from server_state import active_games, lobbies, store_lobby

SORRY = "Something went wrong: nothing was changed"


def report(where):
    """A bug: write it down, from inside the `except` that caught it."""
    print(f"[error] {where}")
    traceback.print_exc()


def _loud():
    return os.environ.get("CRASH_LOUDLY") == "1"        # the tests: a bug must fail them


def _tell(message):
    emit("game_error", {"msg": message})
    emit("error", {"msg": message})


def through(event, handler, *args):
    """Run the handler of a live message (under STATE_LOCK)."""
    lobby_id = args[0].get("lobby_id") if args and isinstance(args[0], dict) else None
    lobby_id = lobby_id if isinstance(lobby_id, str) else None
    rooms, games = set(lobbies), set(active_games)
    room, game = copy.deepcopy(lobbies.get(lobby_id)), active_games.get(lobby_id)
    game_was = dict(game) if game is not None else None
    try:
        return handler(*args)
    except BadForm as e:            # (forms are read before anything is changed)
        _tell(str(e))
    except Exception:
        report(f"live message {event}")
        store.db.session.rollback()
        for new in set(active_games) - games:
            del active_games[new]
        for new in set(lobbies) - rooms:
            del lobbies[new]
            store_lobby(new)
        if game is not None:
            game.clear()
            game.update(game_was)
            active_games[lobby_id] = game
        if room is not None:
            lobbies[lobby_id] = room
            store_lobby(lobby_id)
        if _loud():
            raise
        if event == "connect":
            return False            # refused: the browser tries again
        if event != "disconnect":
            _tell(SORRY)


def for_requests(app):
    """The same for the HTTP routes."""
    @app.before_request
    def readable_address():
        if "\0" in request.path:
            return jsonify({"error": "Not found"}), 404

    @app.errorhandler(BadForm)
    def bad_form(error):
        return jsonify({"error": str(error)}), 400

    @app.errorhandler(Exception)
    def failed(error):
        if isinstance(error, HTTPException):
            return error
        report(f"{request.method} {request.path}")
        store.db.session.rollback()
        if _loud():
            raise error
        return jsonify({"error": SORRY}), 500
