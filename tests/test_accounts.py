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
