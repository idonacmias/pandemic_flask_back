"""The game commands: socket event name -> rule call.

Shared by the socket layer (live games) and the event checker (replaying
recorded games), so both run exactly the same code for a command.
Each handler takes (state, player_id, data) where data is the event payload.
"""
from . import game_logic as rules


def _move_player(state, player_id, data):
    rules.move_player(state, player_id, data.get("city"),
                      move_type=data.get("move_type") or None,
                      pawn_id=data.get("pawn_id") or None,
                      card_name=data.get("card") or None)


def _play_event(state, player_id, data):
    rules.play_event(state, player_id, data.get("card"),
                     target_city=data.get("city") or None,
                     pawn_id=data.get("pawn_id") or None,
                     infection_card=data.get("infection_card") or None,
                     order=data.get("order") or None,
                     remove_city=data.get("remove_city") or None)


HANDLERS = {
    # the 8 actions (current player, 4 per turn) + the Dispatcher's answer
    "move_player": _move_player,
    "build_research_station": lambda s, p, d: rules.build_research_station(s, p, d.get("remove_city") or None),
    "treat_disease": lambda s, p, d: rules.treat_disease(s, p, d.get("color") or None),
    "share_knowledge": lambda s, p, d: rules.share_knowledge(s, p, d.get("player_id"), d.get("card") or None,
                                                             d.get("direction", "give")),
    "discover_cure": lambda s, p, d: rules.discover_cure(s, p, d.get("color") or None, d.get("cards") or None),
    "answer_request": lambda s, p, d: rules.answer_request(s, p, bool(d.get("accept"))),
    "take_event": lambda s, p, d: rules.take_event(s, p, d.get("card")),
    "pass_turn": lambda s, p, d: rules.pass_turn(s, p),
    # end of turn, hand limit, events
    "continue_drawing": lambda s, p, d: rules.continue_drawing(s, p),
    "infect_cities": lambda s, p, d: rules.infect_cities(s, p),
    "discard_card": lambda s, p, d: rules.discard_card(s, p, d.get("card")),
    "play_event": _play_event,
    # not an action: someone new takes the seat of a player who left
    # (sent by the newcomer, so not registered like the others: see game_events)
    "take_seat": lambda s, p, d: rules.take_seat(s, p, d.get("seat"), d.get("name") or "?"),
}

SEAT_EVENTS = {"take_seat"}


def run_action(state, event, player_id, data):
    """Run one command. Returns False if `event` is not a command."""
    handler = HANDLERS.get(event)
    if handler is None:
        return False
    handler(state, player_id, data)
    return True
