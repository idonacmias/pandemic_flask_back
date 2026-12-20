"""Accounts and guests: /register, /login (with or without a password),
/account/password, /logout, several devices, the login limit.
Run from back/:  python -m unittest discover tests"""
import os
import tempfile
import unittest
from unittest import mock
from tests.database import test_database, REAL_HASH   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("accounts", _tmp.name)
os.environ["MAIL_MODE"] = "test"           # never real email from the tests (lib/mailer.py)
from app import app, socketio            # noqa: E402  (after DATABASE_URL)
import db as store                        # noqa: E402
import routes                             # noqa: E402
os.environ.pop("DATABASE_URL", None)


def browser():
    return app.test_client()


class AccountTests(unittest.TestCase):
    def setUp(self):
        routes.login_limit.failures.clear()

    def test_register_then_log_in_on_another_device(self):
        phone, laptop = browser(), browser()
        r = phone.post("/register", json={"name": "Rina", "password": "secret-pass"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.get_json()["name"], r.get_json()["account"]), ("Rina", True))
        r = laptop.post("/login", json={"name": "rina", "password": "secret-pass"})     # any case
        self.assertEqual(r.status_code, 200)
        self.assertEqual(laptop.get("/me").get_json()["id"], phone.get("/me").get_json()["id"])
        laptop.post("/logout")                                    # one device logs out
        self.assertEqual(laptop.get("/me").status_code, 401)
        self.assertEqual(phone.get("/me").status_code, 200)       # the other stays in

    def test_names_belong_to_their_account(self):
        browser().post("/register", json={"name": "Omer", "password": "secret-pass"})
        r = browser().post("/register", json={"name": "OMER", "password": "another-pass"})
        self.assertEqual((r.status_code, r.get_json()["error"]), (400, "That name is taken"))
        r = browser().post("/login", json={"name": " omer "})                          # as a guest
        self.assertEqual(r.status_code, 400)
        self.assertIn("belongs to an account", r.get_json()["error"])
        r = browser().post("/login", json={"name": "Omer", "password": "wrong-pass"})
        self.assertEqual((r.status_code, r.get_json()["error"]), (400, "Wrong name or password"))
        r = browser().post("/register", json={"name": "Short", "password": "1234567"})
        self.assertEqual(r.status_code, 400)

    def test_a_guest_becomes_an_account_and_keeps_their_profile(self):
        b = browser()
        guest = b.post("/login", json={"name": "Noa"}).get_json()
        self.assertFalse(guest["account"])
        self.assertEqual(b.post("/login", json={"name": "Noa B"}).get_json()["id"], guest["id"])   # renamed
        account = b.post("/register", json={"name": "Noa", "password": "secret-pass"}).get_json()
        self.assertEqual((account["id"], account["account"]), (guest["id"], True))
        self.assertEqual(b.get("/me").get_json()["name"], "Noa")
        # a guest chosen after that is someone new, and the account's cookie here is gone
        other = b.post("/login", json={"name": "Somebody"}).get_json()
        self.assertNotEqual(other["id"], guest["id"])

    def test_change_password(self):
        b = browser()
        b.post("/register", json={"name": "Dana", "password": "first-pass"})
        r = b.post("/account/password", json={"old": "nope-nope", "new": "second-pass"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(b.post("/account/password", json={"old": "first-pass", "new": "second-pass"}).status_code, 200)
        self.assertEqual(browser().post("/login", json={"name": "Dana", "password": "first-pass"}).status_code, 400)
        self.assertEqual(browser().post("/login", json={"name": "Dana", "password": "second-pass"}).status_code, 200)
        guest = browser()
        guest.post("/login", json={"name": "Gil"})
        self.assertEqual(guest.post("/account/password", json={"old": "x", "new": "yyyyyyyy"}).status_code, 400)

    def test_too_many_wrong_passwords_wait(self):
        browser().post("/register", json={"name": "Tal", "password": "right-pass"})
        b = browser()
        for _ in range(5):
            self.assertEqual(b.post("/login", json={"name": "Tal", "password": "wrong"}).status_code, 400)
        r = b.post("/login", json={"name": "Tal", "password": "right-pass"})
        self.assertEqual((r.status_code, r.get_json()["error"]), (429, "Too many tries: wait a few minutes"))

    def test_passwords_are_kept_scrambled_the_strong_way(self):
        """The real thing, once (the other tests use a quick one: tests/database.py)."""
        with mock.patch.object(store, "generate_password_hash", REAL_HASH):
            browser().post("/register", json={"name": "Strong", "password": "secret-pass"})
        with app.app_context():
            kept = store.account_by_name("Strong").password_hash
        self.assertRegex(kept, r"^scrypt:32768:8:1\$")
        self.assertNotIn("secret-pass", kept)
        for password, status in (("secret-pass", 200), ("secret-pasS", 400)):
            self.assertEqual(browser().post("/login", json={"name": "Strong", "password": password}).status_code, status)

    def test_the_socket_knows_the_account(self):
        b = browser()
        b.post("/register", json={"name": "Yael", "password": "secret-pass"})
        io = socketio.test_client(app, flask_test_client=b)
        logged = next(m for m in io.get_received() if m["name"] == "logged_in")["args"][0]
        self.assertEqual((logged["name"], logged["account"]), ("Yael", True))


if __name__ == "__main__":
    unittest.main()


class LoginLifetimeTests(unittest.TestCase):
    def setUp(self):
        routes.login_limit.failures.clear()

    def test_a_session_ends_with_its_cookie(self):
        from datetime import timedelta
        import db as store
        b = app.test_client()
        b.post("/register", json={"name": "Olga", "password": "olga-pass-1"})
        self.assertEqual(b.get("/me").status_code, 200)
        with app.app_context():
            for session in store.SessionModel.query.all():
                session.created_at -= timedelta(seconds=store.SESSION_MAX_AGE + 60)
            store.db.session.commit()
        self.assertEqual(b.get("/me").status_code, 401)            # an old cookie logs nobody in
        with app.app_context():
            self.assertGreaterEqual(store.cleanup_logins(), 1)       # and the daily cleanup deletes it
            self.assertEqual(store.SessionModel.query.count(), 0)

    def test_two_sign_ups_with_one_name_at_the_same_moment(self):
        """The second one's check ran before the first was saved: a clear answer, no crash."""
        from unittest import mock
        import db as store
        self.assertEqual(app.test_client().post("/register", json={"name": "Twin", "password": "twin-pass-1"})
                         .status_code, 200)
        with mock.patch.object(store, "account_by_name", return_value=None):
            r = app.test_client().post("/register", json={"name": "twin", "password": "twin-pass-2"})
        self.assertEqual((r.status_code, r.get_json()["error"]), (400, "That name is taken"))

    def test_the_limit_forgets_old_failures(self):
        limit = routes.FailureLimit(tries=2, window=0.05)
        limit.failed("k"); limit.failed("k")
        self.assertTrue(limit.blocked("k"))
        import time
        time.sleep(0.06)
        self.assertFalse(limit.blocked("k"))
        self.assertEqual(limit.failures, {})                      # nothing kept for good


# ── Unique names ─────────────────────────────────────────────────────────────

def guest(name):
    """A guest with an open socket: (browser, socket, player id)."""
    b = browser()
    r = b.post("/login", json={"name": name})
    assert r.status_code == 200, r.get_json()
    return b, socketio.test_client(app, flask_test_client=b), r.get_json()["id"]


def away(player_id, minutes):
    """The player was last seen `minutes` ago."""
    from datetime import timedelta
    with app.app_context():
        store.db.session.get(store.PlayerModel, player_id).last_seen = store._now() - timedelta(minutes=minutes)
        store.db.session.commit()


def seen_ago(player_id):
    """How long ago the player was last seen, in seconds."""
    with app.app_context():
        seen = store.db.session.get(store.PlayerModel, player_id).last_seen
    seen = seen if seen.tzinfo else seen.replace(tzinfo=store.timezone.utc)
    return (store._now() - seen).total_seconds()


def name_taken(io):
    """The name_taken messages the socket got (empty: the name is still theirs)."""
    return [m["args"][0] for m in io.get_received() if m["name"] == "name_taken"]


def in_a_started_game(b, io, partner_name):
    """b's guest sits in a started game with a second guest."""
    other, other_io, _ = guest(partner_name)
    io.emit("create_lobby", {"name": "Table", "difficulty": 4, "max_player": 4})
    room = next(m["args"][0]["id"] for m in io.get_received() if m["name"] == "lobby_created")
    io.emit("join_lobby", {"lobby_id": room})
    other_io.emit("join_lobby", {"lobby_id": room})
    other_io.emit("set_ready", {"lobby_id": room, "ready": True})
    io.emit("start_game", {"lobby_id": room})
    import server_state
    assert room in server_state.active_games
    return room


class UniqueNameTests(unittest.TestCase):
    def setUp(self):
        routes.login_limit.failures.clear()

    # who may take a name

    def test_an_account_name_is_refused_with_a_free_suggestion(self):
        browser().post("/register", json={"name": "Bob", "password": "secret-pass"})
        browser().post("/register", json={"name": "Bob2", "password": "secret-pass"})
        r = browser().post("/login", json={"name": "bob"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["suggestion"], "bob3")             # as typed
        self.assertEqual(browser().post("/login", json={"name": "Bob3"}).status_code, 200)
        r = browser().post("/register", json={"name": "BOB", "password": "secret-pass"})    # sign-up too
        self.assertEqual((r.status_code, r.get_json()["suggestion"]), (400, "BOB4"))

    def test_a_guest_name_is_refused_to_other_guests_while_they_are_here(self):
        guest("Zohar")
        r = browser().post("/login", json={"name": " ZOHAR "})
        self.assertEqual((r.status_code, r.get_json()["error"]), (400, "That name is taken"))
        self.assertEqual(r.get_json()["suggestion"], "ZOHAR2")

    def test_a_guest_name_stays_theirs_for_a_day_after_they_leave(self):
        b, io, zion = guest("Zion")
        io.disconnect()
        away(zion, 23 * 60)
        self.assertEqual(browser().post("/login", json={"name": "Zion"}).status_code, 400)
        away(zion, 25 * 60)
        self.assertEqual(browser().post("/login", json={"name": "Zion"}).status_code, 200)

    def test_renaming_to_another_guests_name_is_refused_to_ones_own_is_fine(self):
        guest("Hila")
        b, _, me = guest("Hadas")
        self.assertEqual(b.post("/login", json={"name": "Hila"}).status_code, 400)
        r = b.post("/login", json={"name": "HADAS"})               # one's own name, another case
        self.assertEqual((r.status_code, r.get_json()["id"]), (200, me))

    def test_a_new_account_takes_a_guests_name_at_once(self):
        guest("Maya")
        r = browser().post("/register", json={"name": "Maya", "password": "secret-pass"})
        self.assertEqual(r.status_code, 200)

    def test_a_guest_becoming_an_account_keeps_their_own_name(self):
        b, _, me = guest("Lior")
        r = b.post("/register", json={"name": "Lior", "password": "secret-pass"})
        self.assertEqual((r.status_code, r.get_json()["id"]), (200, me))

    # a guest whose name an account took

    def test_a_guest_who_is_here_keeps_the_name(self):
        b, io, _ = guest("Shai")
        browser().post("/register", json={"name": "Shai", "password": "secret-pass"})
        io.disconnect()                                             # a page refresh
        io = socketio.test_client(app, flask_test_client=b)
        self.assertEqual(name_taken(io), [])
        self.assertEqual(b.get("/me").get_json()["name"], "Shai")

    def test_a_guest_back_after_ten_minutes_chooses_a_new_name(self):
        for minutes, must_choose in ((9, False), (11, True)):
            with self.subTest(minutes=minutes):
                name = f"Eden{minutes}"
                b, io, me = guest(name)
                io.disconnect()
                browser().post("/register", json={"name": name, "password": "secret-pass"})
                away(me, minutes)
                taken = name_taken(socketio.test_client(app, flask_test_client=b))
                self.assertEqual(bool(taken), must_choose)
                if must_choose:
                    self.assertIn("games and statistics are saved", taken[0]["msg"])
                    self.assertEqual(taken[0]["suggestion"], f"{name}2")
                    r = b.post("/login", json={"name": taken[0]["suggestion"]})
                    self.assertEqual((r.status_code, r.get_json()["id"]), (200, me))   # same profile

    def test_in_a_started_game_the_guest_has_an_hour(self):
        for minutes, must_choose in ((50, False), (70, True)):
            with self.subTest(minutes=minutes):
                name = f"Gal{minutes}"
                b, io, me = guest(name)
                room = in_a_started_game(b, io, f"Partner{minutes}")
                io.disconnect()
                browser().post("/register", json={"name": name, "password": "secret-pass"})
                away(me, minutes)
                self.assertEqual(bool(name_taken(socketio.test_client(app, flask_test_client=b))), must_choose)
                import server_state
                seats = [p["id"] for p in server_state.active_games[room]["game_state"]["players"]]
                self.assertIn(me, seats)                            # the seat stays theirs either way

    def test_a_guest_back_after_a_day_whose_name_another_guest_took(self):
        b, io, me = guest("Yoav")
        io.disconnect()
        away(me, 25 * 60)
        guest("Yoav")
        taken = name_taken(socketio.test_client(app, flask_test_client=b))
        self.assertEqual(taken[0]["suggestion"], "Yoav2")

    # last_seen

    def test_last_seen_is_saved_on_connect_and_on_leave(self):
        b, io, me = guest("Seen")
        away(me, 60)
        io.disconnect()
        self.assertLess(seen_ago(me), 5)                            # on leave
        away(me, 60)
        socketio.test_client(app, flask_test_client=b)
        self.assertLess(seen_ago(me), 5)                            # on connect

    def test_last_seen_is_saved_every_five_minutes_while_online(self):
        import lobby_events
        self.assertEqual(lobby_events.SEEN_EVERY, 5 * 60)
        _, _, online = guest("Online")
        _, io, gone = guest("Gone")
        io.disconnect()
        away(online, 60)
        away(gone, 60)
        with app.app_context():
            lobby_events.refresh_last_seen()
        self.assertLess(seen_ago(online), 5)
        self.assertGreater(seen_ago(gone), 50 * 60)                 # not online: left as it was
