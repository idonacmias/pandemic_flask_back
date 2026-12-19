"""The game commands: each is a dataclass with the fields it needs and the
rule it plays (MOVES: socket event name -> class).

Shared by the socket layer (live games) and the event checker (replaying
recorded games), so both run exactly the same code for a command. What is
saved of a command is its fields (lib/forms.py): a new field needs only its
line in the class. Give it a default: the games saved before don't have it."""
from dataclasses import dataclass

from . import game_logic as rules
from .forms import BadForm, free_text, read


class Move:
    def forget_unused(self, state):
        """Empty the fields this command doesn't need now (the rules wouldn't
        even look at them), so nothing else is saved with it."""

    def play(self, state, player_id):
        raise NotImplementedError


# ── The 8 actions (current player, 4 per turn) + the Dispatcher's answer ────

@dataclass
class MovePlayer(Move):
    city: str | None = None
    move_type: str | None = None
    pawn_id: str | None = None          # Dispatcher
    card: str | None = None             # Operations Expert

    def forget_unused(self, state):
        if self.move_type != rules.OPERATIONS_FLIGHT:
            self.card = None

    def play(self, state, player_id):
        rules.move_player(state, player_id, self.city, move_type=self.move_type,
                          pawn_id=self.pawn_id, card_name=self.card)


@dataclass
class BuildResearchStation(Move):
    remove_city: str | None = None      # when all 6 are built

    def forget_unused(self, state):
        if state["research_stations_left"] > 0:
            self.remove_city = None

    def play(self, state, player_id):
        rules.build_research_station(state, player_id, self.remove_city)


@dataclass
class TreatDisease(Move):
    color: str | None = None

    def play(self, state, player_id):
        rules.treat_disease(state, player_id, self.color)


@dataclass
class ShareKnowledge(Move):
    player_id: str | None = None
    card: str | None = None
    direction: str | None = None        # give (the default) | take

    def play(self, state, player_id):
        rules.share_knowledge(state, player_id, self.player_id, self.card, self.direction or "give")


@dataclass
class DiscoverCure(Move):
    color: str | None = None
    cards: list[str] | None = None

    def play(self, state, player_id):
        rules.discover_cure(state, player_id, self.color, self.cards)


@dataclass
class AnswerRequest(Move):
    accept: bool = False

    def play(self, state, player_id):
        rules.answer_request(state, player_id, self.accept)


@dataclass
class TakeEvent(Move):
    card: str | None = None

    def play(self, state, player_id):
        rules.take_event(state, player_id, self.card)


@dataclass
class PassTurn(Move):
    def play(self, state, player_id):
        rules.pass_turn(state, player_id)


# ── End of turn, hand limit, events ─────────────────────────────────────────

@dataclass
class ContinueDrawing(Move):
    def play(self, state, player_id):
        rules.continue_drawing(state, player_id)


@dataclass
class InfectCities(Move):
    def play(self, state, player_id):
        rules.infect_cities(state, player_id)


@dataclass
class DiscardCard(Move):
    card: str | None = None

    def play(self, state, player_id):
        rules.discard_card(state, player_id, self.card)


@dataclass
class PlayEvent(Move):
    card: str | None = None
    city: str | None = None
    pawn_id: str | None = None
    infection_card: str | None = None
    order: list[str] | None = None      # (Forecast, in games saved before arrange_forecast)
    remove_city: str | None = None      # when all 6 are built

    USES = {rules.AIRLIFT: {"city", "pawn_id"}, rules.GOVERNMENT_GRANT: {"city", "remove_city"},
            rules.RESILIENT_POPULATION: {"infection_card"}, rules.FORECAST: {"order"}}

    def forget_unused(self, state):
        uses = self.USES.get(self.card, set())
        if state["research_stations_left"] > 0:
            uses = uses - {"remove_city"}
        for name in {"city", "pawn_id", "infection_card", "order", "remove_city"} - uses:
            setattr(self, name, None)

    def play(self, state, player_id):
        rules.play_event(state, player_id, self.card, target_city=self.city, pawn_id=self.pawn_id,
                         infection_card=self.infection_card, order=self.order, remove_city=self.remove_city)


@dataclass
class ArrangeForecast(Move):
    order: list[str] | None = None

    def play(self, state, player_id):
        rules.arrange_forecast(state, player_id, self.order)


@dataclass
class TakeSeat(Move):
    """Not an action: someone new takes the seat of a player who left. (Made
    by the server for the newcomer, so not registered like the others: see
    game_events.)"""
    seat: str | None = None
    name: str | None = free_text()

    def play(self, state, player_id):
        rules.take_seat(state, player_id, self.seat, self.name or "?")


MOVES = {
    "move_player": MovePlayer,
    "build_research_station": BuildResearchStation,
    "treat_disease": TreatDisease,
    "share_knowledge": ShareKnowledge,
    "discover_cure": DiscoverCure,
    "answer_request": AnswerRequest,
    "take_event": TakeEvent,
    "pass_turn": PassTurn,
    "continue_drawing": ContinueDrawing,
    "infect_cities": InfectCities,
    "discard_card": DiscardCard,
    "play_event": PlayEvent,
    "arrange_forecast": ArrangeForecast,
    "take_seat": TakeSeat,
}

SEAT_EVENTS = {"take_seat"}


def read_move(event, data):
    """The command a client sent, or a recorded one (IllegalMove if it can't be)."""
    try:
        return read(MOVES[event], data)
    except BadForm as e:
        raise rules.IllegalMove(str(e)) from None


def run_action(state, event, player_id, data):
    """Run one command. Returns False if `event` is not a command."""
    if event not in MOVES:
        return False
    read_move(event, data).play(state, player_id)
    return True
