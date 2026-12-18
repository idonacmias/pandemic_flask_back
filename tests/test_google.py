"""Log in with Google: /auth/google/start and /callback, with Google's side
faked (lib/google_login.identity), and the ID token checks.
Run from back/:  python -m unittest discover tests"""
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
        routes.login_limit.failures.clear()

    def tearDown(self):
        os.environ["GOOGLE_CLIENT_ID"] = os.environ["GOOGLE_CLIENT_SECRET"] = ""

    def google(self, browser, claims, next_page="/lobbies"):
        """Go through "Continue with Google" as the player with these claims;
        returns where the server sends the browser at the end."""
        r = browser.get(f"/auth/google/start?next={next_page}&lang=he")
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

    def test_an_account_with_that_confirmed_email_is_connected(self):
        b = app.test_client()
        b.post("/register", json={"name": "Maya Gee", "password": "secret-pass"})
        with app.app_context():
            player = routes.store.account_by_name("Maya Gee")
            player.email, player.email_key = "maya@gee.example", "maya@gee.example"
            routes.store.db.session.commit()
        other = app.test_client()
        self.google(other, {"sub": "g-4", "name": "Maya K", "email": "MAYA@GEE.example", "email_verified": True})
        me = other.get("/me").get_json()
        self.assertEqual((me["name"], me["google"], me["password"]), ("Maya Gee", True, True))
        self.assertEqual(me["id"], b.get("/me").get_json()["id"])

    def test_the_profile_connects_google_to_the_account(self):
        b = app.test_client()
        b.post("/register", json={"name": "Tal Gee", "password": "secret-pass"})
        self.google(b, {"sub": "g-5", "name": "Someone Else", "email_verified": False}, next_page="/profile")
        me = b.get("/me").get_json()
        self.assertEqual((me["name"], me["google"]), ("Tal Gee", True))
        other = app.test_client()
        self.google(other, {"sub": "g-5", "name": "Someone Else"})
        self.assertEqual(other.get("/me").get_json()["id"], me["id"])

    def test_cancelled_expired_or_failed(self):
        b = app.test_client()
        b.get("/auth/google/start?next=/lobbies")
        r = b.get("/auth/google/callback?state=not-the-one&code=x")
        self.assertIn("google_error=The%20Google%20login%20took%20too%20long", r.headers["Location"])
        r = b.get("/auth/google/start?next=/lobbies")
        state = parse_qs(urlparse(r.headers["Location"]).query)["state"][0]
        r = b.get(f"/auth/google/callback?state={state}&error=access_denied")
        self.assertIn("google_error=Google%20login%20was%20cancelled", r.headers["Location"])
        r = b.get(f"/auth/google/callback?state={state}&code=x")       # the cookie was used up
        self.assertIn("took%20too%20long", r.headers["Location"])
        fail = google_login.GoogleError("Google login didn't work: try again")
        r = b.get("/auth/google/start?next=//evil.example")
        state = parse_qs(urlparse(r.headers["Location"]).query)["state"][0]
        with mock.patch.object(google_login, "identity", side_effect=fail):
            r = b.get(f"/auth/google/callback?state={state}&code=x")
        self.assertTrue(r.headers["Location"].startswith(f"{PAGES}/?next=%2Flobbies&google_error=Google"))
        self.assertEqual(b.get("/me").status_code, 401)

    def test_the_id_token_checks(self):
        self.assertEqual(google_login.check_id_token(token(sub="s"))["sub"], "s")
        for bad in (token(sub="s", aud="another-app"), token(sub="s", iss="https://evil.example"),
                    token(sub="s", exp=time.time() - 5), token(), "not-a-token", None):
            with self.assertRaises(google_login.GoogleError):
                google_login.check_id_token(bad)


if __name__ == "__main__":
    unittest.main()
