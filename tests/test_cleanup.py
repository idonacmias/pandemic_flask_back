"""Old games are deleted (games.cleanup_old_games): finished ones a year after
they ended, unfinished ones after two years without a move. Their statistics,
scores and profiles stay. Run from back/:  python -m unittest discover tests"""
import os
import tempfile
import unittest
from datetime import timedelta
from tests.database import test_database, POSTGRES   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("cleanup", _tmp.name)
os.environ.setdefault("SMTP_USER", "")      # never real email from the tests (see lib/mailer.py)
from app import app                       # noqa: E402  (after DATABASE_URL)
import db as store                        # noqa: E402
import games                              # noqa: E402
import server_state                       # noqa: E402
from lib.locking import STATE_LOCK       # noqa: E402
from tests.test_stats import Client, play_until_the_end   # noqa: E402
os.environ.pop("DATABASE_URL", None)


def new_game(name, finish):
    a, b = Client(f"{name}-A"), Client(f"{name}-B")
    room = a.new_room(name, 4)
    for c in (a, b):
        c.emit("join_lobby", lobby_id=room)
    b.emit("set_ready", lobby_id=room, ready=True)
    a.emit("start_game", lobby_id=room)
    if finish:
        play_until_the_end([a, b], room)
    return room, a


def age(room, days):
    """As if the game ended (or last moved) `days` ago."""
    with app.app_context():
        when = store._now() - timedelta(days=days)
        record = store.db.session.get(store.GameRecordModel, room)
        record.updated_at = when
        row = store.db.session.get(store.GameStatsModel, room)
        if row is not None:
            row.finished_at = when
        store.db.session.commit()


def cleanup():
    with app.app_context(), STATE_LOCK:
        return games.cleanup_old_games()


class CleanupTests(unittest.TestCase):
    def test_finished_games_go_after_a_year_their_statistics_stay(self):
        old, ann = new_game("Old", finish=True)
        fresh, _ = new_game("Fresh", finish=True)
        age(old, 366)
        age(fresh, 300)
        self.assertIn(old, cleanup())
        with app.app_context():
            self.assertIsNone(store.db.session.get(store.GameRecordModel, old))
            self.assertEqual(store.GameEventModel.query.filter_by(game_id=old).count(), 0)
            self.assertEqual(store.GameMemberModel.query.filter_by(game_id=old).count(), 0)
            self.assertIsNotNone(store.db.session.get(store.GameStatsModel, old))           # kept
            self.assertIsNotNone(store.db.session.get(store.GameRecordModel, fresh))        # not a year yet
        profile = ann.http.get("/player/me").get_json()
        game = next(g for g in profile["games"] if g["lobby_id"] == old)
        self.assertEqual((game["name"], game["replay"]), ("Old", False))                  # no replay any more
        self.assertEqual(ann.http.get(f"/replay/{old}").status_code, 404)
        self.assertEqual(ann.http.get(f"/game/{old}/stats").status_code, 200)

    def test_a_finished_game_without_statistics_gets_them_first(self):
        room, _ = new_game("NoStats", finish=True)
        with app.app_context():
            store.StatsMemberModel.query.filter_by(game_id=room).delete()
            store.db.session.delete(store.db.session.get(store.GameStatsModel, room))
            store.db.session.commit()
        age(room, 400)                                   # (no stats row: only the record's time)
        self.assertIn(room, cleanup())
        with app.app_context():
            self.assertIsNotNone(store.db.session.get(store.GameStatsModel, room))
            self.assertEqual(store.StatsMemberModel.query.filter_by(game_id=room).count(), 2)

    def test_unfinished_games_go_after_two_years_without_a_move(self):
        idle, _ = new_game("Idle", finish=False)
        busy, _ = new_game("Busy", finish=False)
        age(idle, 731)
        age(busy, 700)
        gone = cleanup()
        self.assertIn(idle, gone)
        self.assertNotIn(busy, gone)
        self.assertNotIn(idle, server_state.active_games)          # forgotten by the server too
        self.assertNotIn(idle, server_state.lobbies)
        self.assertIn(busy, server_state.active_games)
        with app.app_context():
            self.assertIsNone(store.db.session.get(store.GameRecordModel, idle))
            self.assertIsNotNone(store.db.session.get(store.GameRecordModel, busy))


if __name__ == "__main__":
    unittest.main()
