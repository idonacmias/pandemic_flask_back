"""Email for accounts, in test mode (no SMTP settings: lib/mailer.outbox):
confirming an address, "forgot my password", the reset link.
Run from back/:  python -m tools.run_tests"""
import json
import os
import re
import tempfile
import unittest
from datetime import timedelta
from tests.database import test_database, POSTGRES   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("email", _tmp.name)
os.environ["PUBLIC_URL"] = ""                # the default address, whatever back/.env says
os.environ["MAIL_MODE"] = "test"           # never real email from the tests (lib/mailer.py)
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
        routes.clear_login_limits()
        routes.reset_limit.failures.clear()
        routes.account_mail.limit.sent.clear()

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

    def test_a_new_password_ends_the_links_sent_before(self):
        """Someone who knew the old password may have asked for a link to their own address."""
        b = self.account("Nina", "nina@example.com")
        app.test_client().post("/account/email/confirm", json={"code": code_in(mailer.outbox[-1], "confirm-email")})
        for by_reset in (False, True):
            password = "second-pass" if by_reset else "first-pass"
            routes.account_mail.limit.sent.clear()
            b.post("/account/email", json={"email": "thief@example.com", "password": password})
            link = code_in(mailer.outbox[-1], "confirm-email")
            if by_reset:
                b.post("/password/forgot", json={"name": "Nina"})
                r = b.post("/password/reset", json={"code": code_in(mailer.outbox[-1], "reset-password"), "password": "third-pass"})
            else:
                r = b.post("/account/password", json={"old": "first-pass", "new": "second-pass"})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(b.post("/account/email/confirm", json={"code": link}).status_code, 400)
            self.assertEqual(b.get("/me").get_json()["email"], "nina@example.com")

    def test_forgot_says_the_same_whoever_asks(self):
        self.account("NoMail")                                   # an account without an email
        b = app.test_client()
        b.post("/login", json={"name": "JustAGuest"})
        for name in ("NoMail", "nobody-at-all", "someone@nowhere.org", "JustAGuest"):
            r = app.test_client().post("/password/forgot", json={"name": name})
            self.assertEqual((r.status_code, r.get_json()), (200, {"ok": True}))
        self.assertEqual(mailer.outbox, [])                      # but nothing was sent

    def test_a_stranger_gets_at_most_3_emails_and_no_text_of_the_sender(self):
        c = app.test_client()
        c.post("/register", json={"name": "Visit evil.example", "password": "12345678"})
        ask = lambda email: c.post("/account/email", json={"email": email, "password": "12345678"})
        self.assertEqual([ask(e).status_code for e in ("victim@gmail.com", "vic.tim@gmail.com", "Victim+1@gmail.com",
                                                       "victim+2@googlemail.com")], [200, 200, 200, 429])
        r = app.test_client().post("/register", json={"name": "Other", "password": "12345678", "email": "victim@gmail.com"})
        self.assertEqual((r.status_code, r.get_json()["error"]), (429, "Too many emails: try again in an hour"))
        self.assertEqual(app.test_client().post("/register", json={"name": "Other", "password": "12345678"}).status_code, 200)
        self.assertEqual(len(mailer.outbox), 3)
        self.assertNotIn("evil.example", "".join(m["subject"] + m["text"] for m in mailer.outbox))

    def test_at_most_10_emails_from_one_internet_address(self):
        register = lambda i, at: app.test_client().post(
            "/register", json={"name": f"Player {i}", "password": "12345678", "email": f"p{i}@example.com"},
            environ_base={"REMOTE_ADDR": at}).status_code
        self.assertEqual([register(i, "1.1.1.1") for i in range(11)], [200] * 10 + [429])
        self.assertEqual(register(20, "2.2.2.2"), 200)

    def test_only_emails_that_go_out_count(self):
        c = app.test_client()
        c.post("/register", json={"name": "Clumsy", "password": "12345678"})
        for _ in range(4):                                        # a wrong password, a taken name
            c.post("/account/email", json={"email": "clumsy@example.com", "password": "wrong"})
            app.test_client().post("/register", json={"name": "Clumsy", "password": "12345678", "email": "clumsy@example.com"})
        self.assertEqual(c.post("/account/email", json={"email": "clumsy@example.com", "password": "12345678"}).status_code, 200)

    def test_the_mail_limit_ends_after_an_hour(self):
        now = [0]
        limit = routes.account_mail.MailLimit(clock=lambda: now[0])
        for _ in range(3):
            self.assertIsNotNone(limit.take("a@b.cc", "1.1.1.1"))
        now[0] = 3599
        self.assertIsNone(limit.take("a@b.cc", "1.1.1.1"))
        now[0] = 3600
        self.assertIsNotNone(limit.take("a@b.cc", "1.1.1.1"))
        self.assertEqual(len(limit.sent), 1)                      # nothing kept for good

    def test_a_refused_reset_leaves_the_last_link_working(self):
        c = app.test_client()
        c.post("/register", json={"name": "Keeper", "password": "12345678", "email": "keeper@example.com"})
        c.post("/account/email/confirm", json={"code": code_in(mailer.outbox[-1], "confirm-email")})
        for name in ("Keeper", "Keeper", "keeper@example.com"):   # with the confirmation: 4 emails asked for
            routes.reset_limit.failures.clear()
            self.assertEqual(app.test_client().post("/password/forgot", json={"name": name}).get_json(), {"ok": True})
        self.assertEqual(len(mailer.outbox), 3)
        r = app.test_client().post("/password/reset", json={"code": code_in(mailer.outbox[-1], "reset-password"), "password": "new-pass1"})
        self.assertEqual(r.status_code, 200)

    def test_reset_links_expire_and_are_limited(self):
        b = self.account("Lior", "lior@example.com")
        app.test_client().post("/account/email/confirm", json={"code": code_in(mailer.outbox[-1], "confirm-email")})
        mailer.outbox.clear()
        routes.account_mail.limit.sent.clear()                   # (the confirmation counts there too)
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

    def test_reset_by_a_name_with_an_at_sign(self):
        self.account("dj@home", "dj@example.com")
        app.test_client().post("/account/email/confirm", json={"code": code_in(mailer.outbox[-1], "confirm-email")})
        mailer.outbox.clear()
        app.test_client().post("/password/forgot", json={"name": "dj@home"})
        self.assertEqual([m["to"] for m in mailer.outbox], ["dj@example.com"])

    def test_log_in_by_email(self):
        def log_in(text, password):
            r = app.test_client().post("/login", json={"name": text, "password": password})
            return r.status_code, r.get_json().get("name") or r.get_json()["error"]

        b = app.test_client()
        b.post("/register", json={"name": "Noga", "password": "noga-secret", "email": "noga@example.com"})
        status, error = log_in("noga@example.com", "noga-secret")          # not confirmed yet
        self.assertEqual(status, 400)
        self.assertIn("only after you confirm it", error)
        b.post("/account/email/confirm", json={"code": code_in(mailer.outbox[-1], "confirm-email")})
        self.assertEqual(log_in(" NOGA@Example.com ", "noga-secret"), (200, "Noga"))
        self.assertEqual(log_in("noga", "noga-secret"), (200, "Noga"))
        self.assertEqual(log_in("noga@example.com", "wrong-secret")[0], 400)

        # an account named like that email: each password opens its own account
        app.test_client().post("/register", json={"name": "noga@example.com", "password": "copycat-pass"})
        self.assertEqual(log_in("noga@example.com", "noga-secret"), (200, "Noga"))
        self.assertEqual(log_in("noga@example.com", "copycat-pass"), (200, "noga@example.com"))

    def test_brevo_request(self):
        """Brevo's API gets the email as JSON with the key in a header; its errors come back readable."""
        import io
        import urllib.error
        from unittest import mock
        sent = []

        class Reply(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_urlopen(request, timeout):
            sent.append(request)
            if request.get_header("Api-key") == "bad":
                raise urllib.error.HTTPError(request.full_url, 401, "", {}, io.BytesIO(b'{"message":"Key not found"}'))
            return Reply(b'{"messageId": "<1@brevo>"}')

        settings = {"BREVO_API_KEY": "key-1", "MAIL_FROM": "game@example.com", "MAIL_MODE": ""}
        with mock.patch.dict(os.environ, settings), mock.patch("urllib.request.urlopen", fake_urlopen):
            self.assertEqual(mailer.how(), "brevo")
            self.assertEqual(mailer.send_brevo("p@example.com", "Hi", "Text"), {"messageId": "<1@brevo>"})
            os.environ["BREVO_API_KEY"] = "bad"
            with self.assertRaisesRegex(urllib.error.URLError, "Brevo said 401: .*Key not found"):
                mailer.send_brevo("p@example.com", "Hi", "Text")
        body = json.loads(sent[0].data)
        self.assertEqual((sent[0].full_url, sent[0].get_header("Api-key")), (mailer.BREVO_URL, "key-1"))
        self.assertEqual(body, {"sender": {"name": "Pandemic Game", "email": "game@example.com"},
                                "to": [{"email": "p@example.com"}], "subject": "Hi", "textContent": "Text"})
        self.assertEqual(mailer.how(), "test")                       # back to the tests' own mode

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
