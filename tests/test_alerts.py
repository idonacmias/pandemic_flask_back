"""Bugs and failed saves are emailed to ERROR_EMAIL (lib/alerts.py): what the
email says, what it must not say, and how many go out.

Run from back/:  python -m unittest tests.test_alerts
"""
import os
import tempfile
import threading
import unittest
from unittest import mock
from tests.database import test_database, log_in_as_guest   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("alerts", _tmp.name)
os.environ["MAIL_MODE"] = "test"           # never real email from the tests (lib/mailer.py)
from app import app, socketio              # noqa: E402  (after DATABASE_URL)
import db as store                         # noqa: E402
import games                               # noqa: E402
import server_state                        # noqa: E402
from lib import alerts, mailer             # noqa: E402
os.environ.pop("DATABASE_URL", None)


class AlertsTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict(os.environ, {"ERROR_EMAIL": "owner@example.com", "CRASH_LOUDLY": ""}).start()
        self.now = 0
        mock.patch.object(alerts, "limit", alerts.AlertLimit(clock=lambda: self.now)).start()
        mailer.outbox.clear()

    def bug(self, where="somewhere", error=None):
        try:
            raise error or RuntimeError("it broke")
        except Exception as e:
            alerts.report(where, e)

    def other_bug(self, number):
        """A bug on a line of its own."""
        code = compile("\n" * number + "raise RuntimeError('it broke')", "other.py", "exec")
        try:
            exec(code)
        except RuntimeError as e:
            alerts.report("somewhere", e)

    # what goes out

    def test_the_email(self):
        self.bug("saving a game")
        [mail] = mailer.outbox
        self.assertEqual((mail["to"], mail["subject"]), ("owner@example.com", "Pandemic error: RuntimeError"))
        for text in ("saving a game", "RuntimeError: it broke", "tests/test_alerts.py", "in bug", "raise error or"):
            self.assertIn(text, mail["text"])

    def test_nothing_goes_out_without_an_address(self):
        with mock.patch.dict(os.environ, {"ERROR_EMAIL": ""}):
            self.bug()
        self.assertEqual(mailer.outbox, [])

    def test_the_cause_is_named(self):
        try:
            try:
                raise KeyError("first")
            except KeyError as e:
                raise RuntimeError("second") from e
        except RuntimeError as e:
            alerts.report("somewhere", e)
        self.assertIn("KeyError: 'first'", mailer.outbox[0]["text"])

    def test_no_values_of_a_failed_save(self):
        """A database error's text has all the values it was saving."""
        with app.app_context():
            store.db.session.add(store.PlayerModel(id="1", name="x", email="private@example.com", password_hash="HASH-1"))
            store.db.session.commit()
            store.db.session.add(store.PlayerModel(id="1", name="x", email="private2@example.com", password_hash="HASH-2"))
            try:
                store.db.session.commit()
            except Exception as e:
                store.db.session.rollback()
                self.assertIn("HASH-2", str(e))
                alerts.report("signing up", e)
        text = mailer.outbox[0]["text"]
        self.assertIn("IntegrityError", text)
        for private in ("HASH", "private"):
            self.assertNotIn(private, text)

    # how many

    def test_the_same_bug_once_an_hour_with_a_count(self):
        for _ in range(4):
            self.bug()
        self.assertEqual(len(mailer.outbox), 1)
        self.now = 3601
        self.bug()
        self.assertEqual(len(mailer.outbox), 2)
        self.assertIn("3 more times since the last email", mailer.outbox[1]["text"])
        self.assertNotIn("more times", mailer.outbox[0]["text"])

    def test_another_bug_goes_out_at_once(self):
        self.other_bug(1), self.other_bug(2)
        self.assertEqual(len(mailer.outbox), 2)

    def test_at_most_ten_a_day(self):
        for i in range(15):
            self.other_bug(i)
        self.assertEqual(len(mailer.outbox), 10)
        self.assertIn("last one for today", mailer.outbox[-1]["text"])
        self.now = 24 * 3600 + 1
        self.other_bug(20)
        self.assertEqual(len(mailer.outbox), 11)

    def test_a_failing_mailer_makes_nothing_worse(self):
        with mock.patch.object(mailer, "send", side_effect=RuntimeError("no mail")):
            self.bug()

    # where they come from

    def test_a_request(self):
        client = app.test_client()
        with mock.patch.object(store, "guest_login", side_effect=RuntimeError("it broke")):
            r = client.post("/login", json={"name": "Private Name"})
        self.assertEqual(r.status_code, 500)
        self.assertNotIn("it broke", str(r.get_json()))
        self.assertIn("POST /login", mailer.outbox[0]["text"])
        self.assertNotIn("Private Name", mailer.outbox[0]["text"])

    def test_the_address_of_a_shared_game_is_not_in_it(self):
        with mock.patch.object(store.db.session, "get", side_effect=RuntimeError("x")), \
                mock.patch.object(server_state.store, "player_by_token", side_effect=RuntimeError("x")):
            r = app.test_client().get("/replay/secret-game-id")
        self.assertEqual(r.status_code, 500)
        self.assertNotIn("secret-game-id", mailer.outbox[0]["text"])
        self.assertIn("/replay/<", mailer.outbox[0]["text"])

    def test_a_player_mistake_is_not_an_error(self):
        client = app.test_client()
        client.post("/login", json={"name": ""})
        client.post("/login", json=[1])
        client.get("/nowhere")
        client.get("/login")
        self.assertEqual(mailer.outbox, [])

    def test_a_live_message(self):
        http = app.test_client()
        log_in_as_guest(http, "Ann")
        io = socketio.test_client(app, flask_test_client=http)
        with mock.patch("lobby_events.Lobby", side_effect=RuntimeError("it broke")):
            io.emit("create_lobby", {"name": "Room", "difficulty": 4, "max_player": 2})
        io.disconnect()
        self.assertIn("live message create_lobby", mailer.outbox[0]["text"])

    def test_a_move_that_could_not_be_saved(self):
        """The game goes on, so nobody would notice."""
        game = {"lobby_id": "g", "seq": 1, "game_state": {"status": "playing"}}
        with app.app_context(), mock.patch.object(store, "add_game_event", side_effect=RuntimeError("disk full")):
            games.record_change(game, "move_player", "p", {}, {"status": "playing"})
        games._needs_snapshot.discard("g")
        self.assertIn("disk full", mailer.outbox[0]["text"])

    def test_a_crash_in_the_background(self):
        def job():
            raise RuntimeError("it broke")
        thread = threading.Thread(target=job)
        with mock.patch("sys.stderr"):
            thread.start()
            thread.join()
        self.assertIn("in the background", mailer.outbox[0]["text"])


if __name__ == "__main__":
    unittest.main()
