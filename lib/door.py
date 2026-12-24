"""The one place where a failing request or live message ends. The code inside
doesn't hide its errors: they come out here, where what was half done is put
back (lib/before.py), the error is written down (report) and the player is
told, without its details.

  BadForm          the message itself can't be (lib/forms.py): told why
  anything else    a bug of ours: "Something went wrong"
"""
import os
import sys

from flask import jsonify, request
from flask_socketio import emit
from werkzeug.exceptions import HTTPException

import db as store
from lib import alerts
from lib.before import Before
from lib.forms import BadForm
from server_state import players

SORRY = "Something went wrong: nothing was changed"
SORRY_SAVED = "Something went wrong, but what you did was saved"


def report(where):
    """A bug: write it down and email it, from inside the `except` that caught it."""
    alerts.report(where, sys.exc_info()[1])


def _loud():
    return os.environ.get("CRASH_LOUDLY") == "1"        # the tests: a bug must fail them


def _tell(message):
    emit("game_error", {"msg": message})
    emit("error", {"msg": message})


def through(socketio, event, handler, *args):
    """Run the handler of a live message (under STATE_LOCK)."""
    lobby_id = args[0].get("lobby_id") if args and isinstance(args[0], dict) else None
    before = Before(socketio, lobby_id if isinstance(lobby_id, str) else None)
    try:
        return handler(*args)
    except BadForm as e:            # (forms are read before anything is changed)
        _tell(str(e))
    except Exception as error:
        report(f"live message {event}")
        told = SORRY
        try:
            if before.put_back():
                told = SORRY_SAVED
        except Exception:           # (the database is gone too, for example)
            report(f"putting back after {event}")
        if _loud():
            raise error
        if event == "connect":
            players.pop(request.sid, None)
            return False            # refused: the browser tries again
        if event != "disconnect":
            _tell(told)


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
        report(f"{request.method} {request.url_rule}")     # (its pattern: an address may hold a private id)
        store.db.session.rollback()
        if _loud():
            raise error
        return jsonify({"error": SORRY}), 500
