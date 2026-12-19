"""The game commands: socket event name -> rule call.

Shared by the socket layer (live games) and the event checker (replaying
recorded games), so both run exactly the same code for a command.
Each handler takes (state, player_id, data) where data is the event payload.
"""
from . import game_logic as rules


def _text(data, key):
    """A text field of the payload, or None (a client may send anything:
    a list where a city name belongs is refused like an unknown city)."""
    value = data.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise rules.IllegalMove(f"{key}: expected text")
    return value


def _texts(data, key):
    """A list of text fields, or None."""
    value = data.get(key)
    if not value:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise rules.IllegalMove(f"{key}: expected a list of names")
    return value


def _move_player(state, player_id, data):
    rules.move_player(state, player_id, _text(data, "city"),
                      move_type=_text(data, "move_type"),
                      pawn_id=_text(data, "pawn_id"),
                      card_name=_text(data, "card"))


def _play_event(state, player_id, data):
    rules.play_event(state, player_id, _text(data, "card"),
                     target_city=_text(data, "city"),
                     pawn_id=_text(data, "pawn_id"),
                     infection_card=_text(data, "infection_card"),
                     order=_texts(data, "order"),
                     remove_city=_text(data, "remove_city"))


HANDLERS = {
    # the 8 actions (current player, 4 per turn) + the Dispatcher's answer
    "move_player": _move_player,
    "build_research_station": lambda s, p, d: rules.build_research_station(s, p, _text(d, "remove_city")),
    "treat_disease": lambda s, p, d: rules.treat_disease(s, p, _text(d, "color")),
    "share_knowledge": lambda s, p, d: rules.share_knowledge(s, p, _text(d, "player_id"), _text(d, "card"),
                                                             _text(d, "direction") or "give"),
    "discover_cure": lambda s, p, d: rules.discover_cure(s, p, _text(d, "color"), _texts(d, "cards")),
    "answer_request": lambda s, p, d: rules.answer_request(s, p, bool(d.get("accept"))),
    "take_event": lambda s, p, d: rules.take_event(s, p, _text(d, "card")),
    "pass_turn": lambda s, p, d: rules.pass_turn(s, p),
    # end of turn, hand limit, events
    "continue_drawing": lambda s, p, d: rules.continue_drawing(s, p),
    "infect_cities": lambda s, p, d: rules.infect_cities(s, p),
    "discard_card": lambda s, p, d: rules.discard_card(s, p, _text(d, "card")),
    "play_event": _play_event,
    "arrange_forecast": lambda s, p, d: rules.arrange_forecast(s, p, _texts(d, "order")),
    # not an action: someone new takes the seat of a player who left
    # (sent by the newcomer, so not registered like the others: see game_events)
    "take_seat": lambda s, p, d: rules.take_seat(s, p, _text(d, "seat"), _text(d, "name") or "?"),
}

SEAT_EVENTS = {"take_seat"}

# The fields each command reads: only these are saved with it (known_fields).
# A new field in a handler above must be added here too (a test checks it).
FIELDS = {
    "move_player": ("city", "move_type", "pawn_id", "card"),
    "build_research_station": ("remove_city",),
    "treat_disease": ("color",),
    "share_knowledge": ("player_id", "card", "direction"),
    "discover_cure": ("color", "cards"),
    "answer_request": ("accept",),
    "take_event": ("card",),
    "discard_card": ("card",),
    "play_event": ("card", "city", "pawn_id", "infection_card", "order", "remove_city"),
    "arrange_forecast": ("order",),
}
TEXT_MAX = 100        # characters: a name or an id (the longest, an id, has 36)
LIST_MAX = 20         # names in a list (a hand, the Forecast cards)


def known_fields(event, data):
    """What a client sent with a command, without anything the command doesn't
    read: it is saved for good, so nobody may hide junk in it. Text that is too
    long to be a name, or can't be one, is refused (IllegalMove)."""
    known = {k: data[k] for k in FIELDS.get(event, ()) if k in data}
    if "accept" in known:
        known["accept"] = bool(known["accept"])
    for value in known.values():
        texts = value if isinstance(value, list) else [value]
        if len(texts) > LIST_MAX or any(isinstance(x, str) and (len(x) > TEXT_MAX or not x.isprintable()) for x in texts):
            raise rules.IllegalMove("That is too much text")
    return known


def run_action(state, event, player_id, data):
    """Run one command. Returns False if `event` is not a command."""
    handler = HANDLERS.get(event)
    if handler is None:
        return False
    handler(state, player_id, data)
    return True
