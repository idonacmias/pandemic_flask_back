"""What is saved of a move: only the fields the game knows, and no long text
in them, so nobody can fill the database with junk. (Replays and undo need
the rest: every field a command reads must be saved.)

Run from back/:  python -m unittest tests.test_recorded_moves
"""
import os
import sys
import tempfile
import unittest

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.name}/test.db"
os.environ["MAIL_MODE"] = "test"           # never real email from the tests (lib/mailer.py)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from app import app                        # noqa: E402  (after DATABASE_URL)
import db as store                         # noqa: E402
from lib import game_actions               # noqa: E402
from lib.game_logic import IllegalMove     # noqa: E402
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
            self.assertTrue(verify_record(store.db.session.get(store.GameRecordModel, self.room))[0])

    def test_long_or_broken_text_in_a_real_field_is_refused(self):
        for field in ("card", "pawn_id", "move_type"):                          # (a drive doesn't need them)
            for text in ("x" * 60_000, "nul\0", "half \ud800"):
                self.ann.emit("move_player", lobby_id=self.room, city=self.next_city, **{field: text})
                self.assertEqual(len(self.ann.received("game_error")), 1, (field, text[:10]))
        self.ann.emit("discover_cure", lobby_id=self.room, color="Red", cards=["Tokyo"] * 5000)
        self.assertEqual(len(self.ann.received("game_error")), 1)
        self.assertEqual(saved(self.room), [])
        self.assertEqual(current(self.room)["city"], "Atlanta")

    def test_yes_or_no_is_saved_as_just_that(self):
        self.assertEqual(game_actions.known_fields("answer_request", {"accept": ["x"] * 9000}), {"accept": True})

    def test_every_field_a_command_reads_is_known(self):
        class Reads(dict):
            def __init__(self):
                super().__init__()
                self.keys_read = set()

            def get(self, key, default=None):
                self.keys_read.add(key)
                return default
        for event, handler in game_actions.HANDLERS.items():
            if event in game_actions.SEAT_EVENTS:                               # (the server makes its data)
                continue
            data = Reads()
            try:
                handler(state(self.room), self.ann.id, data)
            except IllegalMove:
                pass
            self.assertEqual(data.keys_read, set(game_actions.FIELDS.get(event, ())), event)


if __name__ == "__main__":
    unittest.main()
