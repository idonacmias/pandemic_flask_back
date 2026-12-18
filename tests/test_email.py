"""Email for accounts, in test mode (no SMTP settings: lib/mailer.outbox):
confirming an address, "forgot my password", the reset link.
Run from back/:  python -m unittest discover tests"""
import os
import re
import tempfile
import unittest
from datetime import timedelta
from tests.database import test_database, POSTGRES   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("email", _tmp.name)
for key in ("SMTP_USER", "SMTP_PASSWORD", "PUBLIC_URL"):
    os.environ[key] = ""                      # test mode, whatever back/.env says (set: the file can't fill it)
os.environ.setdefault("SMTP_USER", "")      # never real email from the tests (see lib/mailer.py)
from app import app                       # noqa: E402  (after DATABASE_URL)
import db as store                        # noqa: E402
import routes                             # noqa: E402
from lib import mailer                    # noqa: E402
from lib.settings import load_env         # noqa: E402
os.environ.pop("DATABASE_URL", None)


def code_in(mail, page):
    return re.search(rf"/{page}\?code=([\w\-%]+)", mail["text"]).group(1)


class EmailTests(unittest.TestCase):
    def setUp(self):
        mailer.outbox.clear()
        routes.login_limit.failures.clear()
        routes.reset_limit.failures.clear()

    def account(self, name, email=None):
        b = app.test_client()
        r = b.post("/register", json={"name": name, "password": "first-pass", "email": email, "lang": "en"})
        self.assertEqual(r.status_code, 200, r.get_json())
        return b

    def test_confirm_an_email_then_reset_the_password(self):
        phone = self.account("Maya", "maya@example.com")
        laptop = app.test_client()
        laptop.post("/login", json={"name": "Maya", "password": "first-pass"})
        self.assertIsNone(phone.get("/me").get_json()["email"])             # not confirmed yet
        mail = mailer.outbox[-1]
        self.assertEqual((mail["to"], mail["subject"]), ("maya@example.com", "Confirm your email for Pandemic"))
        self.assertIn("http://localhost:8000/confirm-email?code=", mail["text"])
        r = app.test_client().post("/account/email/confirm", json={"code": code_in(mail, "confirm-email")})
        self.assertEqual(r.get_json(), {"name": "Maya", "email": "maya@example.com"})
        self.assertEqual(phone.get("/me").get_json()["email"], "maya@example.com")
        # the link works once
        again = app.test_client().post("/account/email/confirm", json={"code": code_in(mail, "confirm-email")})
        self.assertEqual(again.status_code, 400)

        # forgot: by name or by email, the same answer
        stranger = app.test_client()
        self.assertEqual(stranger.post("/password/forgot", json={"name": "MAYA@example.com"}).get_json(), {"ok": True})
        mail = mailer.outbox[-1]
        self.assertEqual((mail["to"], mail["subject"]), ("maya@example.com", "Reset your Pandemic password"))
        code = code_in(mail, "reset-password")
        self.assertEqual(stranger.post("/password/reset", json={"code": code, "password": "short"}).status_code, 400)
        r = stranger.post("/password/reset", json={"code": code, "password": "brand-new-pass"})
        self.assertEqual((r.status_code, r.get_json()["name"]), (200, "Maya"))
        self.assertEqual(stranger.get("/me").get_json()["name"], "Maya")        # logged in here
        self.assertEqual(phone.get("/me").status_code, 401)                     # every other device out
        self.assertEqual(laptop.get("/me").status_code, 401)
        self.assertEqual(stranger.post("/password/reset", json={"code": code, "password": "x" * 9}).status_code, 400)
        self.assertEqual(app.test_client().post("/login", json={"name": "Maya", "password": "brand-new-pass"}).status_code, 200)

    def test_forgot_says_the_same_whoever_asks(self):
        self.account("NoMail")                                   # an account without an email
        b = app.test_client()
        b.post("/login", json={"name": "JustAGuest"})
        for name in ("NoMail", "nobody-at-all", "someone@nowhere.org", "JustAGuest"):
            r = app.test_client().post("/password/forgot", json={"name": name})
            self.assertEqual((r.status_code, r.get_json()), (200, {"ok": True}))
        self.assertEqual(mailer.outbox, [])                      # but nothing was sent

    def test_reset_links_expire_and_are_limited(self):
        b = self.account("Lior", "lior@example.com")
        app.test_client().post("/account/email/confirm", json={"code": code_in(mailer.outbox[-1], "confirm-email")})
        mailer.outbox.clear()
        for _ in range(5):
            app.test_client().post("/password/forgot", json={"name": "Lior"})
        self.assertEqual(len(mailer.outbox), 3)                  # 3 an hour per account
        code = code_in(mailer.outbox[-1], "reset-password")
        older = code_in(mailer.outbox[0], "reset-password")
        self.assertEqual(app.test_client().post("/password/reset", json={"code": older, "password": "x" * 9}).status_code,
                         400)                                    # only the newest link works
        with app.app_context():
            row = store.db.session.get(store.EmailTokenModel, store._hash(code))
            row.expires_at = store._now() - timedelta(minutes=1)
            store.db.session.commit()
        r = app.test_client().post("/password/reset", json={"code": code, "password": "x" * 9})
        self.assertEqual(r.get_json()["error"], "This link has expired: ask for a new one")
        self.assertEqual(b.get("/me").status_code, 200)          # nothing changed

    def test_changing_the_email_needs_the_password_and_a_free_address(self):
        a = self.account("Adi", "adi@example.com")
        app.test_client().post("/account/email/confirm", json={"code": code_in(mailer.outbox[-1], "confirm-email")})
        b = self.account("Ben")
        r = b.post("/account/email", json={"email": "ADI@example.com", "password": "first-pass"})
        self.assertEqual(r.get_json()["error"], "That email belongs to another account")
        r = b.post("/account/email", json={"email": "ben@example.com", "password": "wrong-pass"})
        self.assertEqual(r.get_json()["error"], "Wrong password")
        r = b.post("/account/email", json={"email": "not an email", "password": "first-pass"})
        self.assertEqual(r.status_code, 400)
        r = b.post("/account/email", json={"email": "ben@example.com", "password": "first-pass", "lang": "he"})
        self.assertEqual(r.get_json(), {"sent_to": "ben@example.com"})
        self.assertIn("פנדמיק", mailer.outbox[-1]["subject"])                 # in Hebrew
        guest = app.test_client()
        guest.post("/login", json={"name": "Visitor"})
        self.assertEqual(guest.post("/account/email", json={"email": "v@example.com", "password": ""}).status_code, 400)
        self.assertEqual(a.get("/me").get_json()["email"], "adi@example.com")

    def test_settings_file(self):
        path = os.path.join(_tmp.name, "test.env")
        with open(path, "w") as f:
            f.write("# comment\nPANDEMIC_TEST_A=one\nPANDEMIC_TEST_B = 'two words'\nEMPTY=\nPANDEMIC_TEST_C=x\n")
        os.environ["PANDEMIC_TEST_C"] = "from the environment"
        try:
            self.assertEqual(sorted(load_env(path)), ["PANDEMIC_TEST_A", "PANDEMIC_TEST_B"])
            self.assertEqual((os.environ["PANDEMIC_TEST_B"], os.environ["PANDEMIC_TEST_C"]),
                             ("two words", "from the environment"))
        finally:
            for k in ("PANDEMIC_TEST_A", "PANDEMIC_TEST_B", "PANDEMIC_TEST_C"):
                os.environ.pop(k, None)


if __name__ == "__main__":
    unittest.main()
