"""The replay of a recorded game, built from its events (db.game_history)."""
from flask import jsonify

import db as store
from lib.event_store import make_diff
from lib.game_logic import public_view
from lib.undo import UNDO_MARK, undone_seqs


def _replay_view(state, reveal=False):
    """A state as the replay shows it: public, and without the "undid" log
    lines (the replay leaves the undone moves out altogether). reveal=True
    (finished games only) adds the draw piles in their order; the seed stays
    out."""
    view = public_view(state)
    if reveal:
        view["player_cards"] = state["player_cards"]
        view["infection_cards"] = state["infection_cards"]
    view["log"] = [line for line in view["log"] if not line.startswith(UNDO_MARK)]
    return view


def replay_response(record, share_token=None, shared=False):
    """The replay payload: the first state and, for every event, the changes it
    made - as the players saw it (public_view: the order of the draw piles and
    the seed stay secret, and the order chosen with Forecast; once the game is
    over all but the seed is included)."""
    try:
        history = list(store.game_history(record))
    except LookupError as e:
        return jsonify({"error": f"This game's history is damaged: {e}"}), 500
    if not history:
        return jsonify({"error": "This game has no recorded events"}), 404

    names = {p["id"]: p["name"] for p in history[0][1]["players"]}
    first_event, first_state = history[0]
    # Undone moves are left out, with their undo: the state after an undo
    # is the state before the move it took back, so skipping both changes
    # nothing else. (The event log itself keeps them: it is append-only.)
    undone = undone_seqs(ev for ev, _ in history)
    reveal = record.status != "playing"      # the game is over: nothing left to spoil
    previous = _replay_view(first_state, reveal)
    steps = []
    for ev, state in history[1:]:
        if ev.seq in undone:
            continue
        view = _replay_view(state, reveal)
        names.update({p["id"]: p["name"] for p in state["players"]})      # (someone may have taken a seat)
        data = dict(ev.data or {})
        if not reveal:
            data.pop("order", None)               # (Forecast: only its player knows the cards to come)
        steps.append({"seq": ev.seq, "event": ev.event, "player": names.get(ev.player_id, ""),
                      "data": data, "changes": make_diff(previous, view)})
        previous = view
    return jsonify({"lobby_id": None if shared else record.lobby_id, "name": record.name,
                    "status": record.status, "result": record.result,
                    "start": _replay_view(first_state, reveal), "decks_revealed": reveal,
                    "undone": sum(ev.event == "undo" for ev, _ in history), "shared": shared, "share_token": share_token,
                    "start_event": first_event.event, "steps": steps,
                    "stats": store.game_stats(record.lobby_id) if reveal else None})
