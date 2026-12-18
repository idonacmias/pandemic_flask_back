"""Migrations (migrations/versions) against SQLite files in a temp folder.
Run from back/:  python -m unittest discover tests"""
import os
import tempfile
import unittest

import flask_migrate
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from flask import Flask
from sqlalchemy import inspect, text

import db as store
from tests.database import test_database, POSTGRES   # noqa: E402


class _DatabaseCase(unittest.TestCase):
    """A fresh SQLite file per test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "m.db")
        os.environ["DATABASE_URL"] = test_database("m", self.tmp.name)
        self.app = Flask(__name__, instance_path=self.tmp.name)
        store.init_db(self.app)
        self.ctx = self.app.app_context()
        self.ctx.push()

    def tearDown(self):
        store.db.session.remove()
        store.db.engine.dispose()
        self.ctx.pop()
        os.environ.pop("DATABASE_URL", None)
        self.tmp.cleanup()

    def differences(self):
        with store.db.engine.connect() as connection:
            diffs = compare_metadata(MigrationContext.configure(connection), store.db.metadata)
        # the first version's `games` table is kept on purpose (legacy import)
        return [d for d in diffs if not (d[0] == "remove_table" and d[1].name == "games")]



class MigrationTests(_DatabaseCase):
    def test_empty_database_gets_the_models_schema(self):
        head = store.upgrade_database()
        self.assertEqual(self.differences(), [])
        with store.db.engine.connect() as connection:
            self.assertEqual(MigrationContext.configure(connection).get_current_revision(), head)
        self.assertEqual(store.upgrade_database(), head)        # running it again changes nothing

    def test_old_database_keeps_its_data(self):
        # a database from before migrations: the baseline tables, no version
        # marker, without the table added last, with a player in it
        flask_migrate.upgrade(directory=store.MIGRATIONS_DIR, revision="0001_baseline")
        with store.db.engine.begin() as connection:
            connection.execute(text("DROP TABLE alembic_version"))
            connection.execute(text("DROP TABLE waiting_lobbies"))
            connection.execute(text("INSERT INTO players (id, name, session_token) VALUES ('p1', 'Ann', 't1')"))
        store.db.engine.dispose()
        for name in os.listdir(self.tmp.name):          # only the backup of the real upgrade counts
            if ".before-" in name:
                os.remove(os.path.join(self.tmp.name, name))

        head = store.upgrade_database()

        self.assertEqual(self.differences(), [])
        self.assertIn("waiting_lobbies", inspect(store.db.engine).get_table_names())
        self.assertEqual(store.db.session.execute(text("SELECT name FROM players")).scalars().all(), ["Ann"])
        self.assertEqual(store.player_by_token("t1").name, "Ann")         # still logged in (0005: sessions)
        if not POSTGRES:                                # (a SQLite file is copied first)
            self.assertTrue(os.path.exists(f"{self.path}.before-{head}"), "no backup made")


if __name__ == "__main__":
    unittest.main()


class RenameMigrationTests(_DatabaseCase):
    """0003: the stored games keep working under the new key names."""

    def store_game(self):
        from tests.test_event_store import record_random_game
        events, final = record_random_game(21, max_events=150)
        game = {"lobby_id": "G1", "name": "g", "members": [], "multi_role": True,
                "game_state": events[0]["snapshot"]}
        store.start_game_record(game, {"test": True})
        for ev in events[1:]:
            game["game_state"] = store.apply_patch(game["game_state"], ev["changes"])
            store.add_game_event(game, ev["seq"], ev["event"], ev["player_id"], ev["data"], ev["changes"],
                                 snapshot=ev["seq"] % 50 == 0)
        store.save_waiting_lobby({"lobby_id": "W1", "name": "w", "multi_role": False})
        return final

    def events(self):
        rows = store.GameEventModel.query.filter_by(game_id="G1").order_by(store.GameEventModel.seq).all()
        return [r.to_dict() for r in rows]

    def test_down_and_up_again(self):
        from lib.event_store import check_events
        from lib.game_actions import run_action
        store.upgrade_database()
        final = self.store_game()
        store.db.session.remove()

        store.db.session.remove()          # (a read left open would block the change on PostgreSQL)
        flask_migrate.downgrade(directory=store.MIGRATIONS_DIR, revision="0002_share_token")
        store.db.session.remove()
        old = self.events()
        self.assertIn("outbreacks", old[0]["snapshot"])                      # the old names
        self.assertIn("multy_role", store.db.session.get(store.GameRecordModel, "G1").lobby)
        self.assertIn("multy_role", store.waiting_lobbies()[0])
        problems = check_events(old, lambda *a: False)                      # chain + checksums only
        self.assertEqual(problems, [], "the downgraded history is not consistent")

        store.upgrade_database()
        store.db.session.remove()
        new = self.events()
        self.assertIn("outbreaks", new[0]["snapshot"])
        self.assertEqual(check_events(new, run_action), [])                 # also replays with the rules
        rebuilt = store.rebuild_game(store.db.session.get(store.GameRecordModel, "G1"))
        self.assertEqual(rebuilt["game_state"], final)
        self.assertTrue(rebuilt["multi_role"])

    def test_a_corrupt_event_stays_corrupt(self):
        store.upgrade_database()
        self.store_game()
        store.db.session.remove()          # (a read left open would block the change on PostgreSQL)
        flask_migrate.downgrade(directory=store.MIGRATIONS_DIR, revision="0002_share_token")
        store.db.session.remove()
        row = store.GameEventModel.query.filter_by(game_id="G1", seq=5).one()
        row.state_hash = "0" * 64                                            # damaged before the upgrade
        store.db.session.commit()
        store.db.session.remove()
        store.upgrade_database()
        store.db.session.remove()
        from lib.event_store import check_events
        problems = check_events(self.events(), lambda *a: False)
        self.assertEqual([(p["seq"], p["kind"]) for p in problems], [(5, "corrupt")])
