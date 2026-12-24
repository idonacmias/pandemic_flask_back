"""Accounts and guests: /register, /login (with or without a password),
/account/password, /logout, several devices, the login limit.
Run from back/:  python -m tools.run_tests"""
import itertools
import os
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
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
        routes.clear_login_limits()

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
        routes.clear_login_limits()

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


class PasswordGuessingTests(unittest.TestCase):
    """5 wrong passwords on one name, and 20 an hour from one internet address
    whatever the names are (routes.login_limit, routes.address_limit)."""
    NAME_WAIT = (429, "Too many tries: wait a few minutes")
    ADDRESS_WAIT = (429, "Too many wrong passwords: try again in an hour")

    def setUp(self):
        routes.clear_login_limits()
        self.addCleanup(routes.clear_login_limits)
        browser().post("/register", json={"name": "Guessed", "password": "right-pass"})

    def login(self, name, password="wrong-pass", address="10.0.0.1"):
        r = browser().post("/login", json={"name": name, "password": password},
                           environ_overrides={"REMOTE_ADDR": address})
        return r.status_code, (r.get_json(silent=True) or {}).get("error")

    def test_one_password_on_many_names(self):
        for i in range(20):
            self.assertEqual(self.login(f"Name {i}")[0], 400, i)
        self.assertEqual(self.login("Name 20"), self.ADDRESS_WAIT)
        self.assertEqual(self.login("Guessed", "right-pass"), self.ADDRESS_WAIT)
        self.assertEqual(self.login("Guessed", "right-pass", "10.0.0.2")[0], 200)     # another home isn't blocked
        guest = browser().post("/login", json={"name": "Just a guest"}, environ_overrides={"REMOTE_ADDR": "10.0.0.1"})
        self.assertEqual(guest.status_code, 200)                                    # no password: no limit

    def test_an_ipv6_home_counts_as_one(self):
        for i in range(20):
            self.login(f"Name {i}", address=f"2001:db8:0:1::{i + 1:x}")
        self.assertEqual(self.login("Name 20", address="2001:db8:0:1::ffff"), self.ADDRESS_WAIT)
        self.assertEqual(self.login("Name 20", address="2001:db8:0:2::1")[0], 400)

    def test_a_correct_login_does_not_reset_the_count(self):
        for i in range(20):
            self.assertEqual(self.login(f"Name {i}")[0], 400)
            if i < 19:
                self.assertEqual(self.login("Guessed", "right-pass")[0], 200)
        self.assertEqual(self.login("Guessed", "right-pass"), self.ADDRESS_WAIT)

    def test_correct_logins_are_not_counted(self):
        for _ in range(30):
            self.assertEqual(self.login("Guessed", "right-pass")[0], 200)

    def test_tries_refused_by_the_name_limit_do_not_use_up_the_address(self):
        for _ in range(5):
            self.login("Guessed")
        for _ in range(30):
            self.assertEqual(self.login("Guessed"), self.NAME_WAIT)
        self.assertEqual(self.login("Somebody else")[0], 400)

    def test_tries_at_the_same_moment_are_all_counted(self):
        checked = []

        def slow_check(name, password):
            checked.append(name)
            time.sleep(0.2)                      # all the others arrive meanwhile
            raise store.WrongPassword("Wrong name or password")

        with mock.patch.object(store, "account_login", slow_check):
            with ThreadPoolExecutor(30) as pool:
                same = list(pool.map(lambda _: self.login("Guessed"), range(30)))
            self.assertEqual(len(checked), 5)
            self.assertEqual(same.count(self.NAME_WAIT), 25)
            checked.clear()
            with ThreadPoolExecutor(30) as pool:
                list(pool.map(lambda i: self.login(f"Name {i}", address="10.0.0.3"), range(30)))
            self.assertEqual(len(checked), 20)

    def test_an_error_of_ours_is_not_counted_as_a_wrong_password(self):
        with mock.patch.object(store, "account_login", side_effect=RuntimeError("database down")):
            for _ in range(6):
                self.assertEqual(self.login("Guessed")[0], 500)
        self.assertEqual(self.login("Guessed", "right-pass")[0], 200)


class ChangedPasswordTests(unittest.TestCase):
    """A new password ends every login of the account but this browser's, which gets a new one."""

    def setUp(self):
        routes.clear_login_limits()
        with app.app_context():
            store.PlayerModel.query.filter_by(name_key="vera").update({"name": "Old", "name_key": None})
            store.db.session.commit()
        self.phone, self.laptop = browser(), browser()
        self.phone.post("/register", json={"name": "Vera", "password": "first-pass"})
        self.laptop.post("/login", json={"name": "Vera", "password": "first-pass"})
        self.id = self.phone.get("/me").get_json()["id"]

    def change(self, old="first-pass", new="second-pass"):
        return self.phone.post("/account/password", json={"old": old, "new": new}).status_code

    def test_the_other_devices_are_logged_out_and_this_one_stays(self):
        stolen = self.phone.get_cookie(store.SESSION_COOKIE).value              # a copy of this browser's login
        self.assertEqual(self.change(), 200)
        self.assertEqual(self.laptop.get("/me").status_code, 401)
        self.assertEqual(self.phone.get("/me").get_json()["id"], self.id)
        thief = browser()
        thief.set_cookie(store.SESSION_COOKIE, stolen)
        self.assertEqual(thief.get("/me").status_code, 401)

    def test_a_refused_change_logs_nobody_out(self):
        for old, new in (("not-it-at-all", "second-pass"), ("first-pass", "short")):
            self.assertEqual(self.change(old, new), 400)
            self.assertEqual(self.laptop.get("/me").status_code, 200)
            self.assertEqual(self.phone.get("/me").status_code, 200)

    def test_open_games_on_the_other_devices_are_closed(self):
        from server_state import sids_of
        other = browser()
        other_id = other.post("/login", json={"name": "Bystander"}).get_json()["id"]
        sockets = [socketio.test_client(app, flask_test_client=b) for b in (self.phone, self.laptop, other)]
        self.assertEqual(len(sids_of(self.id)), 2)
        self.change("not-it-at-all")
        self.assertEqual(len(sids_of(self.id)), 2)
        self.change()
        self.assertEqual(sids_of(self.id), [])                 # (this browser's page connects again by itself)
        self.assertEqual(len(sids_of(other_id)), 1)
        again = socketio.test_client(app, flask_test_client=self.phone)
        self.assertEqual(len(sids_of(self.id)), 1)
        again.disconnect(), sockets[2].disconnect()


class CurrentPasswordGuessingTests(unittest.TestCase):
    """Whoever is logged in (with a stolen login, say) can't guess the password
    without end: 5 wrong ones, then a wait, and 20 an hour, for all the
    places that ask for it together."""
    WAIT = (429, "Too many tries: wait a few minutes")
    HOUR = (429, "Too many wrong passwords: try again in an hour")
    numbers = itertools.count(1)

    def setUp(self):
        routes.clear_login_limits()
        routes.account_mail.limit.sent.clear()
        self.addCleanup(routes.clear_login_limits)
        self.addCleanup(routes.account_mail.limit.sent.clear)
        self.name = f"Owner{next(self.numbers)}"
        self.b = browser()
        self.b.post("/register", json={"name": self.name, "password": "right-pass"})

    def ask(self, path, password, address="10.1.0.1", b=None, **more):
        body = {"/account/password": {"old": password, "new": "right-pass"},
                "/account/email": {"password": password, "email": "owner@example.com"},
                "/account/google": {"password": password}}[path]
        r = (b or self.b).post(path, json={**body, **more}, environ_overrides={"REMOTE_ADDR": address})
        return r.status_code, r.get_json().get("error")

    PATHS = ("/account/password", "/account/email", "/account/google")

    def test_every_place_that_asks_for_it(self):
        for path in self.PATHS:
            with self.subTest(path):
                routes.clear_login_limits()
                for _ in range(5):
                    self.assertEqual(self.ask(path, "wrong-pass"), (400, "Wrong password"))
                self.assertEqual(self.ask(path, "wrong-pass"), self.WAIT)
                self.assertEqual(self.ask(path, "right-pass"), self.WAIT)

    def test_they_count_together_from_any_address(self):
        for i in range(5):
            self.ask(self.PATHS[i % 3], "wrong-pass", f"10.1.1.{i}")
        for path in self.PATHS:
            self.assertEqual(self.ask(path, "right-pass", "10.1.2.1"), self.WAIT)

    def test_twenty_an_hour(self):
        for i in range(20):
            routes.login_limit.failures.clear()                       # (the few minutes are over)
            self.assertEqual(self.ask("/account/password", "wrong-pass", f"10.1.1.{i}")[0], 400)
        routes.login_limit.failures.clear()
        self.assertEqual(self.ask("/account/password", "right-pass", "10.1.2.1"), self.HOUR)

    def test_they_count_for_the_address_too(self):
        for i in range(19):
            routes.login_limit.failures.clear()
            self.ask("/account/password", "wrong-pass")
        r = browser().post("/login", json={"name": "Whoever", "password": "wrong-pass"},
                           environ_overrides={"REMOTE_ADDR": "10.1.0.1"})
        self.assertEqual(r.status_code, 400)
        r = browser().post("/login", json={"name": "Whoever", "password": "wrong-pass"},
                           environ_overrides={"REMOTE_ADDR": "10.1.0.1"})
        self.assertEqual((r.status_code, r.get_json()["error"]), self.HOUR)

    def test_only_a_wrong_password_counts(self):
        for _ in range(8):
            self.assertEqual(self.ask("/account/password", "right-pass", new="short")[0], 400)
            self.assertEqual(self.ask("/account/email", "right-pass", email="not an address")[0], 400)
            self.assertEqual(self.ask("/account/password", "right-pass")[0], 200)

    def test_another_account_is_not_blocked(self):
        for _ in range(6):
            self.ask("/account/password", "wrong-pass")
        other = browser()
        other.post("/register", json={"name": self.name + "b", "password": "right-pass"})
        self.assertEqual(self.ask("/account/password", "right-pass", b=other)[0], 200)
        self.assertEqual(browser().post("/login", json={"name": self.name, "password": "right-pass"}).status_code, 200)

    def test_a_refused_try_uses_up_no_email(self):
        for _ in range(12):
            self.ask("/account/email", "wrong-pass")
        self.assertEqual(routes.account_mail.limit.sent, [])


# ── Unique names ─────────────────────────────────────────────────────────────
# Accounts keep their name. A guest is a guest for one visit: their name is
# theirs while they are here; gone past lobby_events.GUEST_GRACE (or logged
# out), their login ends and the name is free. Back later: a new guest.

def guest(name):
    """A guest with an open socket: (browser, socket, player id)."""
    b = browser()
    r = b.post("/login", json={"name": name})
    assert r.status_code == 200, r.get_json()
    return b, socketio.test_client(app, flask_test_client=b), r.get_json()["id"]


class UniqueNameTests(unittest.TestCase):
    def setUp(self):
        routes.clear_login_limits()
        import lobby_events
        self.lobby_events = lobby_events
        self._grace = (lobby_events.GUEST_GRACE, lobby_events.RESTART_GRACE)
        lobby_events.GUEST_GRACE = lobby_events.RESTART_GRACE = 0.2

    def tearDown(self):
        self.lobby_events.GUEST_GRACE, self.lobby_events.RESTART_GRACE = self._grace

    def wait_past_the_grace(self):
        import time
        time.sleep(0.5)

    # who may take a name

    def test_capital_letters_of_every_language_are_the_same_name(self):
        for held, wanted in (("ÉLODIE", "élodie"), ("élise", "ÉLISE"), ("ЮРИЙ", "юрий"), ("Ωmega", "ωMEGA")):
            guest(held)
            r = browser().post("/login", json={"name": wanted})
            self.assertEqual((r.status_code, r.get_json()["error"]), (400, "That name is taken"), wanted)
            self.assertEqual(r.get_json()["suggestion"], f"{wanted}2")

    def test_an_account_name_is_refused_with_a_free_suggestion(self):
        browser().post("/register", json={"name": "Bob", "password": "secret-pass"})
        browser().post("/register", json={"name": "Bob2", "password": "secret-pass"})
        r = browser().post("/login", json={"name": "bob"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["suggestion"], "bob3")             # as typed
        self.assertEqual(browser().post("/login", json={"name": "Bob3"}).status_code, 200)
        r = browser().post("/register", json={"name": "BOB", "password": "secret-pass"})    # sign-up too
        self.assertEqual((r.status_code, r.get_json()["suggestion"]), (400, "BOB4"))

    def test_an_account_playing_as_guest_cannot_take_its_own_name(self):
        """("Play as guest" in an account's browser makes a new guest.)"""
        b = browser()
        b.post("/register", json={"name": "Uri", "password": "secret-pass"})
        r = b.post("/login", json={"name": "URI"})
        self.assertEqual((r.status_code, r.get_json()["suggestion"]), (400, "URI2"))
        # never the account's own name either (a guest can't have it)
        other = browser()
        other.post("/register", json={"name": "Uri2", "password": "secret-pass"})
        r = other.post("/login", json={"name": "uri"})
        self.assertEqual(r.get_json()["suggestion"], "uri3")

    def test_a_guest_name_is_refused_to_other_guests_while_they_are_here(self):
        guest("Zohar")
        r = browser().post("/login", json={"name": " ZOHAR "})
        self.assertEqual((r.status_code, r.get_json()["error"]), (400, "That name is taken"))
        self.assertEqual(r.get_json()["suggestion"], "ZOHAR2")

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

    # a guest is a guest for one visit

    def test_a_guest_who_logs_out_frees_the_name(self):
        b, io, _ = guest("Itai")
        io.disconnect()
        b.post("/logout")
        self.assertEqual(b.post("/login", json={"name": "Itai"}).status_code, 200)      # the same browser
        b.post("/logout")
        self.assertEqual(browser().post("/login", json={"name": "itai"}).status_code, 200)   # or another
        self.assertEqual(browser().post("/login", json={"name": "ITAI"}).status_code, 400)   # held again

    def test_a_guest_gone_past_the_grace_is_gone_for_good(self):
        b, io, me = guest("Shai")
        io.disconnect()
        self.wait_past_the_grace()
        self.assertEqual(b.get("/me").status_code, 401)            # back: a new guest
        r = browser().post("/login", json={"name": "Shai"})        # the name is free
        self.assertEqual(r.status_code, 200)
        self.assertNotEqual(r.get_json()["id"], me)

    def test_a_page_refresh_keeps_the_guest_and_the_name(self):
        b, io, me = guest("Eden")
        io.disconnect()
        socketio.test_client(app, flask_test_client=b)              # back within the grace
        self.wait_past_the_grace()
        self.assertEqual(b.get("/me").get_json()["id"], me)
        self.assertEqual(browser().post("/login", json={"name": "Eden"}).status_code, 400)

    def test_an_account_gone_stays_logged_in(self):
        b = browser()
        b.post("/register", json={"name": "Stays", "password": "secret-pass"})
        socketio.test_client(app, flask_test_client=b).disconnect()
        self.wait_past_the_grace()
        self.assertEqual(b.get("/me").status_code, 200)

    def test_after_a_restart_guests_who_do_not_come_back_are_gone(self):
        away, _ = browser(), None
        away.post("/login", json={"name": "Away"})                 # logged in, never back after the restart
        here, _, _ = guest("Back")
        self.lobby_events.forget_absent_players(app, socketio)
        self.wait_past_the_grace()
        self.assertEqual(away.get("/me").status_code, 401)
        self.assertEqual(here.get("/me").status_code, 200)
        self.assertEqual(browser().post("/login", json={"name": "Away"}).status_code, 200)
