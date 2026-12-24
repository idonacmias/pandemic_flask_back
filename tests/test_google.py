"""Log in with Google: /auth/google/start and /callback, with Google's side
faked (lib/google_login.identity), and the ID token checks.
Run from back/:  python -m tools.run_tests"""
import base64
import json
import os
import tempfile
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse
from tests.database import test_database   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("google", _tmp.name)
os.environ["PUBLIC_URL"] = ""                # the default address, whatever back/.env says
os.environ["GOOGLE_CLIENT_ID"] = ""          # (set by each test, whatever back/.env says)
os.environ["GOOGLE_CLIENT_SECRET"] = ""
os.environ["MAIL_MODE"] = "test"
from app import app                       # noqa: E402  (after DATABASE_URL)
import routes                             # noqa: E402
from lib import google_login              # noqa: E402
os.environ.pop("DATABASE_URL", None)

CLIENT = "test-client.apps.googleusercontent.com"
PAGES = "http://localhost:8000"


def token(**claims):
    """An ID token as Google's token address gives it (the signature isn't read)."""
    body = {"iss": "https://accounts.google.com", "aud": CLIENT, "exp": time.time() + 600, **claims}
    part = base64.urlsafe_b64encode(json.dumps(body).encode()).rstrip(b"=").decode()
    return f"header.{part}.signature"


class GoogleTests(unittest.TestCase):
    def setUp(self):
        os.environ["GOOGLE_CLIENT_ID"], os.environ["GOOGLE_CLIENT_SECRET"] = CLIENT, "test-secret"
        routes.clear_login_limits()

    def tearDown(self):
        os.environ["GOOGLE_CLIENT_ID"] = os.environ["GOOGLE_CLIENT_SECRET"] = ""

    def google(self, browser, claims, next_page="/lobbies", link=""):
        """Go through "Continue with Google" as the player with these claims;
        returns where the server sends the browser at the end."""
        r = browser.get(f"/auth/google/start?next={next_page}&lang=he&link={link}")
        self.assertEqual(r.status_code, 302)
        asked = parse_qs(urlparse(r.headers["Location"]).query)
        self.assertEqual((asked["client_id"][0], asked["hl"][0]), (CLIENT, "he"))
        self.assertEqual(asked["redirect_uri"][0], "http://localhost/auth/google/callback")
        with mock.patch.object(google_login, "identity", return_value=claims) as identity:
            r = browser.get(f"/auth/google/callback?state={asked['state'][0]}&code=the-code")
        if identity.called:
            code, redirect_uri, verifier = identity.call_args.args
            self.assertEqual((code, redirect_uri), ("the-code", asked["redirect_uri"][0]))
            self.assertEqual(google_login._challenge(verifier), asked["code_challenge"][0])
        self.assertEqual(r.status_code, 302)
        return r.headers["Location"]

    def test_off_until_set_up(self):
        b = app.test_client()
        self.assertTrue(b.get("/auth/google").get_json()["enabled"])
        os.environ["GOOGLE_CLIENT_SECRET"] = ""
        self.assertFalse(b.get("/auth/google").get_json()["enabled"])
        where = b.get("/auth/google/start?next=/lobbies").headers["Location"]
        self.assertTrue(where.startswith(f"{PAGES}/?next=%2Flobbies&google_error="), where)

    def test_a_new_player_gets_an_account(self):
        b = app.test_client()
        where = self.google(b, {"sub": "g-1", "name": "Dana Gee", "email": "Dana@gee.example", "email_verified": True},
                            next_page="/room/abc")
        self.assertEqual(where, f"{PAGES}/room/abc")
        me = b.get("/me").get_json()
        self.assertEqual((me["name"], me["account"], me["password"], me["google"], me["email"]),
                         ("Dana Gee", True, False, True, "Dana@gee.example"))
        # on another device, the same Google account is the same player
        other = app.test_client()
        self.google(other, {"sub": "g-1", "name": "Dana L.", "email": "dana@gee.example", "email_verified": True})
        self.assertEqual(other.get("/me").get_json()["id"], me["id"])
        self.assertEqual(other.get("/me").get_json()["name"], "Dana Gee")       # (the name stays)
        # no password: logging in by name says so; a password can be added without an old one
        r = app.test_client().post("/login", json={"name": "Dana Gee", "password": "anything-1"})
        self.assertEqual(r.get_json()["error"], "This account logs in with Google")
        self.assertEqual(b.post("/account/password", json={"new": "now-a-pass"}).status_code, 200)
        r = app.test_client().post("/login", json={"name": "dana gee", "password": "now-a-pass"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(b.get("/me").get_json()["password"])

    def test_a_guest_becomes_the_account(self):
        b = app.test_client()
        guest = b.post("/login", json={"name": "Yoni Gee"}).get_json()
        self.google(b, {"sub": "g-2", "name": "Yonatan Gee", "email": "yoni@gee.example", "email_verified": True})
        me = b.get("/me").get_json()
        self.assertEqual((me["id"], me["name"], me["account"]), (guest["id"], "Yonatan Gee", True))

    def test_a_taken_name_gets_a_number(self):
        app.test_client().post("/register", json={"name": "Avi Gee", "password": "secret-pass"})
        b = app.test_client()
        self.google(b, {"sub": "g-3", "name": "avi gee", "email_verified": False, "email": "x@gee.example"})
        me = b.get("/me").get_json()
        self.assertEqual((me["name"], me["email"]), ("avi gee 2", None))       # (an unconfirmed email isn't taken)

    def test_an_account_with_that_gmail_is_connected(self):
        b = app.test_client()
        b.post("/register", json={"name": "Maya Gee", "password": "secret-pass"})
        b.post("/register", json={"name": "Maya Two", "password": "secret-pass"})
        with app.app_context():
            for name, email in (("Maya Gee", "maya.gee.test@gmail.com"), ("Maya Two", "maya@gee.example")):
                player = routes.store.account_by_name(name)
                player.email, player.email_key = email, email
            routes.store.db.session.commit()
        other = app.test_client()
        self.google(other, {"sub": "g-4", "name": "Maya K", "email": "Maya.Gee.Test@gmail.com", "email_verified": True})
        me = other.get("/me").get_json()
        self.assertEqual((me["name"], me["google"], me["password"]), ("Maya Gee", True, True))
        # an address outside Gmail and Workspace may have changed hands since Google confirmed it: a new account
        third = app.test_client()
        self.google(third, {"sub": "g-4b", "name": "Maya Two", "email": "maya@gee.example", "email_verified": True})
        self.assertEqual(third.get("/me").get_json()["name"], "Maya Two 2")
        # the same address on a Workspace domain (hd) is the owner's
        self.assertTrue(google_login.owns_email({"email": "a@school.example", "email_verified": True, "hd": "school.example"}))

    def test_the_profile_connects_google_with_the_password(self):
        b = app.test_client()
        b.post("/register", json={"name": "Tal Gee", "password": "secret-pass"})
        r = b.post("/account/google", json={"password": "wrong-pass"})
        self.assertEqual((r.status_code, r.get_json()["error"]), (400, "Wrong password"))
        code = b.post("/account/google", json={"password": "secret-pass"}).get_json()["code"]
        self.google(b, {"sub": "g-5", "name": "Someone Else", "email_verified": False}, next_page="/profile", link=code)
        me = b.get("/me").get_json()
        self.assertEqual((me["name"], me["google"]), ("Tal Gee", True))
        other = app.test_client()
        self.google(other, {"sub": "g-5", "name": "Someone Else"})
        self.assertEqual(other.get("/me").get_json()["id"], me["id"])
        r = b.post("/account/google", json={"password": "secret-pass"})
        self.assertEqual(r.get_json()["error"], "Google is connected already")

    def test_without_the_password_a_logged_in_account_is_never_connected(self):
        # someone else at a computer where Tom is logged in uses their own Google account
        b = app.test_client()
        tom = b.post("/register", json={"name": "Tom Gee", "password": "secret-pass"}).get_json()
        self.google(b, {"sub": "g-6", "name": "Visitor Gee"})
        self.assertEqual(b.get("/me").get_json()["name"], "Visitor Gee")       # their own account
        tom_again = app.test_client()
        tom_again.post("/login", json={"name": "Tom Gee", "password": "secret-pass"})
        self.assertFalse(tom_again.get("/me").get_json()["google"])
        self.assertEqual(tom_again.get("/me").get_json()["id"], tom["id"])
        # a code asked for by one account doesn't connect another
        code = tom_again.post("/account/google", json={"password": "secret-pass"}).get_json()["code"]
        where = self.google(b, {"sub": "g-7", "name": "Visitor Gee"}, link=code)
        self.assertIn("google_error=", where)
        self.assertFalse(tom_again.get("/me").get_json()["google"])
        # a Google account connected elsewhere isn't moved
        code = tom_again.post("/account/google", json={"password": "secret-pass"}).get_json()["code"]
        where = self.google(tom_again, {"sub": "g-6", "name": "Visitor Gee"}, link=code)
        self.assertIn("connected%20to%20another%20account", where)
        self.assertEqual(tom_again.get("/me").get_json()["id"], tom["id"])

    def test_no_password_changes_need_a_recent_google_login(self):
        b = app.test_client()
        self.google(b, {"sub": "g-8", "name": "Lior Gee"})
        with app.app_context():                   # the login was 20 minutes ago
            for session in routes.store.SessionModel.query.all():
                session.created_at = session.created_at - routes.store.timedelta(minutes=20)
            routes.store.db.session.commit()
        for path, body in (("/account/password", {"new": "now-a-pass"}), ("/account/email", {"email": "l@gee.example"})):
            r = b.post(path, json=body)
            self.assertEqual((r.status_code, r.get_json()["error"]), (403, "For safety, log in with Google again first"))
        self.google(b, {"sub": "g-8", "name": "Lior Gee"})                    # again: a new session
        self.assertEqual(b.post("/account/password", json={"new": "now-a-pass"}).status_code, 200)

    def test_cancelled_expired_or_failed(self):
        b = app.test_client()
        b.get("/auth/google/start?next=/lobbies")
        r = b.get("/auth/google/callback?state=not-the-one&code=x")
        self.assertIn("google_error=The%20Google%20login%20took%20too%20long", r.headers["Location"])
        r = b.get("/auth/google/callback?state=%C3%A9&code=x")              # (not ASCII)
        self.assertIn("took%20too%20long", r.headers["Location"])
        r = b.get("/auth/google/start?next=/lobbies")
        state = parse_qs(urlparse(r.headers["Location"]).query)["state"][0]
        r = b.get(f"/auth/google/callback?state={state}&error=access_denied")
        self.assertIn("google_error=Google%20login%20was%20cancelled", r.headers["Location"])
        r = b.get(f"/auth/google/callback?state={state}&code=x")       # the cookie was used up
        self.assertIn("took%20too%20long", r.headers["Location"])
        fail = google_login.GoogleError("Google login didn't work: try again")
        for elsewhere in ("//evil.example", "/%5Cevil.example", "/%09/evil.example", "https://evil.example"):
            r = b.get(f"/auth/google/start?next={elsewhere}")                # (browsers read \\ as /)
            state = parse_qs(urlparse(r.headers["Location"]).query)["state"][0]
            with mock.patch.object(google_login, "identity", side_effect=fail):
                r = b.get(f"/auth/google/callback?state={state}&code=x")
            self.assertTrue(r.headers["Location"].startswith(f"{PAGES}/?next=%2Flobbies&google_error=Google"), elsewhere)
        self.assertEqual(b.get("/me").status_code, 401)

    def test_the_id_token_checks(self):
        self.assertEqual(google_login.check_id_token(token(sub="s"))["sub"], "s")
        for bad in (token(sub="s", aud="another-app"), token(sub="s", iss="https://evil.example"),
                    token(sub="s", exp=time.time() - 5), token(), "not-a-token", None):
            with self.assertRaises(google_login.GoogleError):
                google_login.check_id_token(bad)


if __name__ == "__main__":
    unittest.main()
