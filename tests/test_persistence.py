"""Database tests (SQLite in a temp file). Run from back/:  python -m unittest discover tests"""
import copy
import json
import os
import tempfile
import unittest

from flask import Flask
from sqlalchemy import text

import db as store
from lib import schema
from tests.test_event_store import record_random_game
from tests.database import test_database, POSTGRES   # noqa: E402


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATABASE_URL"] = test_database("t", self.tmp.name)
        self.app = Flask(__name__, instance_path=self.tmp.name)
        store.init_db(self.app)
        self.ctx = self.app.app_context()
        self.ctx.push()
        store.db.create_all()

    def tearDown(self):
        store.db.session.remove()
        store.db.engine.dispose()
        self.ctx.pop()
        os.environ.pop("DATABASE_URL", None)
        self.tmp.cleanup()

    def _store(self, events, snapshot_every=None):
        game = {"lobby_id": "L1", "name": "test", "members": [], "game_state": events[0]["snapshot"]}
        store.start_game_record(game, {"test": True})
        for ev in events[1:]:
            game["game_state"] = store.apply_patch(game["game_state"], ev["changes"])
            snap = snapshot_every is not None and ev["seq"] % snapshot_every == 0
            store.add_game_event(game, ev["seq"], ev["event"], ev["player_id"], ev["data"], ev["changes"], snap)
        return game

    def test_share_links(self):
        game = self._store(record_random_game(3, max_events=30)[0])
        record = store.db.session.get(store.GameRecordModel, game["lobby_id"])
        if record.status == "playing":
            with self.assertRaises(ValueError):            # games in progress can't be shared
                store.share_game(record)
            record.status = "lost"
            store.db.session.commit()
        token = store.share_game(record)
        self.assertEqual(store.share_game(record), token)   # the same link every time
        self.assertEqual(store.game_by_share_token(token).lobby_id, game["lobby_id"])
        self.assertIsNone(store.game_by_share_token("wrong"))
        self.assertIsNone(store.game_by_share_token(""))
        store.unshare_game(record)
        self.assertIsNone(store.game_by_share_token(token))

    def test_rebuild_from_events(self):
        events, final = record_random_game(11)
        for every in (None, 7):                       # only the setup snapshot / several
            store.db.session.remove()                 # (an open read would block drop_all on PostgreSQL)
            store.db.drop_all(); store.db.create_all()
            self._store(events, every)
            rebuilt = store.rebuild_game(store.db.session.get(store.GameRecordModel, "L1"))
            self.assertEqual(rebuilt["game_state"], final)
            self.assertEqual(rebuilt["seq"], len(events) - 1)

    def test_none_is_sql_null(self):
        events, _ = record_random_game(12)
        self._store(events[:5])
        nulls = store.db.session.execute(text("SELECT COUNT(*) FROM game_events WHERE snapshot IS NULL")).scalar()
        self.assertEqual(nulls, 4)

    def test_tampered_data_is_refused(self):
        events, _ = record_random_game(13)
        self._store(events[:10])
        ev = store.GameEventModel.query.filter_by(seq=9).one()
        ev.changes = ev.changes + [{"op": "set", "path": ["outbreaks"], "value": 7}]
        store.db.session.commit()
        with self.assertRaises(LookupError):
            store.rebuild_game(store.db.session.get(store.GameRecordModel, "L1"))

    def test_legacy_import(self):
        events, final = record_random_game(14)
        old = {"lobby_id": "OLD", "name": "old game", "members": [], "game_state": copy.deepcopy(final)}
        old["game_state"]["status"] = "playing"
        for key in ("seed", "epidemics_drawn"):
            old["game_state"].pop(key)
        old = schema.rename_game(old, schema.reverse(schema.STATE_KEYS), schema.reverse(schema.LOBBY_KEYS))
        old["multy_role"] = True                                  # the names of the first version
        store.db.session.execute(text("CREATE TABLE games (lobby_id TEXT PRIMARY KEY, data JSON)"))
        store.db.session.execute(text("INSERT INTO games VALUES ('OLD', :d)"), {"d": json.dumps(old)})
        store.db.session.commit()
        self.assertEqual(store.import_legacy_games(), 1)
        self.assertEqual(store.import_legacy_games(), 0)          # only once
        [game] = store.unfinished_games()
        self.assertEqual(game["name"], "old game")
        self.assertIn("seed", game["game_state"])                 # can be replayed from now on
        self.assertIn("infection_cards", game["game_state"])      # renamed on import
        self.assertNotIn("outbreacks", game["game_state"])
        self.assertTrue(game["multi_role"])


if __name__ == "__main__":
    unittest.main()
