"""What is saved of a move: only the fields the game knows, and no long text
in them, so nobody can fill the database with junk. (Replays and undo need
the rest: every field a command reads must be saved.)

Run from back/:  python -m unittest tests.test_recorded_moves
"""
import os
import sys
import tempfile
import unittest
from typing import get_type_hints

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.name}/test.db"
os.environ["MAIL_MODE"] = "test"           # never real email from the tests (lib/mailer.py)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from app import app                        # noqa: E402  (after DATABASE_URL)
import db as store                         # noqa: E402
from lib import game_actions               # noqa: E402
from lib.forms import saved as saved_fields  # noqa: E402
from tests.test_rooms import Client, current, started_game, state  # noqa: E402
from tools.verify_games import verify_record  # noqa: E402


def saved(room):
    """[(event, data)] of the game's recorded commands."""
    with app.app_context():
        events = store.GameEventModel.query.filter_by(game_id=room).order_by(store.GameEventModel.seq)
        return [(ev.event, ev.data) for ev in events][1:]


class RecordedMovesTest(unittest.TestCase):
    def setUp(self):
        self.ann = Client("Ann")
        self.room = started_game(self.ann)
        self.next_city = state(self.room)["cities"]["Atlanta"]["routes"][0]

    def test_junk_next_to_a_move_is_not_saved(self):
        self.ann.emit("move_player", lobby_id=self.room, city=self.next_city, junk="x" * 60_000,
                      covered_by="someone else", more={"a": [1, 2, 3]})
        self.assertEqual(current(self.room)["city"], self.next_city)            # the move itself works
        self.assertEqual(saved(self.room), [("move_player", {"city": self.next_city})])
        with app.app_context():
            self.assertEqual(verify_record(store.db.session.get(store.GameRecordModel, self.room))[1], [])

    def test_long_or_broken_text_in_a_real_field_is_refused(self):
        for field in ("card", "pawn_id", "move_type"):                          # (a drive doesn't need them)
            for text in ("x" * 60_000, "nul\0", "half \ud800"):
                self.ann.emit("move_player", lobby_id=self.room, city=self.next_city, **{field: text})
                self.assertEqual(len(self.ann.received("game_error")), 1, (field, text[:10]))
        self.ann.emit("discover_cure", lobby_id=self.room, color="Red", cards=["Tokyo"] * 5000)
        self.assertEqual(len(self.ann.received("game_error")), 1)
        self.assertEqual(saved(self.room), [])
        self.assertEqual(current(self.room)["city"], "Atlanta")

    def test_a_field_the_move_does_not_need_is_not_saved(self):
        state(self.room)["research_stations_left"] = 5
        here = state(self.room)["discard_infection_cards"][0]["name"]
        for event, needs in (
                ("move_player", {"city": self.next_city}),
                ("build_research_station", {}),
                ("play_event", {"card": "Airlift", "city": "Lima", "pawn_id": self.ann.id}),
                ("play_event", {"card": "Government Grant", "city": "Tokyo"}),
                ("play_event", {"card": "Resilient Population", "infection_card": here}),
                ("play_event", {"card": "One Quiet Night"}),
                ("play_event", {"card": "Forecast"})):
            player = current(self.room)
            player["role"] = "Operations Expert"                                # (builds without a card)
            if event == "play_event":
                player["hand"] = [{"name": needs["card"], "type": "event", "color": None}]
            others = set(get_type_hints(game_actions.MOVES[event])) - {"move_type", "USES"} - set(needs)
            if needs.get("card") == "Airlift" or event == "move_player":
                others -= {"pawn_id"}                                           # (whom to move: checked by the rules)
            elif needs.get("card") == "Forecast":
                others -= {"order"}
            self.ann.emit(event, lobby_id=self.room, **needs,
                          **{name: ["JUNK"] if name == "order" else "JUNK" for name in others})
            self.assertEqual(self.ann.received("game_error"), [], event)
            self.assertEqual(saved(self.room)[-1], (event, needs))

    def test_a_field_the_move_needs_is_kept(self):
        """The same fields, when they do count."""
        player, game = current(self.room), state(self.room)
        player["role"], game["research_stations_left"] = "Operations Expert", 0
        player["hand"] = [{"name": "Lima", "type": "city", "color": "Yellow"}]
        fly = {"city": "Tokyo", "move_type": "operations_flight", "card": "Lima"}
        self.ann.emit("move_player", lobby_id=self.room, **fly)
        self.ann.emit("build_research_station", lobby_id=self.room, remove_city="Atlanta")
        game["research_stations_left"] = 0
        current(self.room)["hand"].append({"name": "Government Grant", "type": "event", "color": None})
        grant = {"card": "Government Grant", "city": "Paris", "remove_city": "Tokyo"}
        self.ann.emit("play_event", lobby_id=self.room, **grant)
        self.assertEqual(self.ann.received("game_error"), [])
        self.assertEqual(saved(self.room), [("move_player", fly), ("build_research_station", {"remove_city": "Atlanta"}),
                                            ("play_event", grant)])

    def test_every_field_of_every_move_is_saved(self):
        """Whatever the dataclass has: a new field needs nothing here."""
        kinds = {str | None: "Tokyo", bool: True, int | None: 4, list[str] | None: ["Tokyo", "Lima"]}
        for event, move in game_actions.MOVES.items():
            sent = {name: kinds[kind] for name, kind in get_type_hints(move).items()}
            self.assertEqual(saved_fields(game_actions.read_move(event, {**sent, "junk": "x"})), sent, event)


if __name__ == "__main__":
    unittest.main()
