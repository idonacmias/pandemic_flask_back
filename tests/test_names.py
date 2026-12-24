"""Names that look the same are the same name (lib/names.py): invisible
characters, and letters of other alphabets that look like English ones.

Run from back/:  python -m unittest tests.test_names
"""
import itertools
import os
import tempfile
import unittest
from tests.database import test_database   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("names", _tmp.name)
os.environ["MAIL_MODE"] = "test"           # never real email from the tests (lib/mailer.py)
from app import app                        # noqa: E402  (after DATABASE_URL)
import db as store                         # noqa: E402
import routes                              # noqa: E402
os.environ.pop("DATABASE_URL", None)

NUMBERS = itertools.count(1)
# (one name, another that looks the same)
SAME = {
    "Russian а": ("Dana", "D\u0430na"), "Russian capitals": ("BOB", "\u0412\u041e\u0412"),
    "Russian, small against capital": ("tom", "\u0422\u041e\u041c"),
    "Greek": ("Nikos", "\u039dik\u03bfs"), "Armenian": ("Sous", "S\u0585us"), "Cherokee": ("Walt", "\u13b3alt"),
    "accent on a Russian letter": ("Zo\u00e9", "Zo\u0435\u0301"), "accent on its own": ("Ren\u00e9", "Rene\u0301"),
    "wide letters": ("Gil", "\uff27\uff49\uff4c"), "mathematical letters": ("Eli", "\U0001d404\U0001d425\U0001d422"),
    "zero width space": ("Omer", "Om\u200ber"), "joiner": ("Rina", "Rina\u200d"), "soft hyphen": ("Noam", "No\u00adam"),
    "right-to-left mark": ("\u05d3\u05e0\u05d4", "\u200f\u05d3\u05e0\u05d4"), "text turned around": ("Yael", "\u202eYael\u202c"),
    "invisible letter": ("Tal", "Tal\u3164"), "empty braille": ("Uri", "Uri\u2800"), "grapheme joiner": ("Lev", "L\u034fev"),
    "special space": ("Ann Lee", "Ann\u00a0Lee"),
}
DIFFERENT = [("Zoe", "Zo\u00e9"), ("\u05d3\u05e0\u05d4", "\u05d3\u05e0\u05d9"), ("\u042e\u0440\u0438\u0439", "\u042e\u0440\u0430"),
             ("Dana", "Dina"), ("\U0001f600", "\U0001f601"), ("\u674e", "\u738b"), ("Bob", "Bob2")]


class NamesTest(unittest.TestCase):
    def setUp(self):
        routes.clear_login_limits()
        self.tag = f" {next(NUMBERS)}x"          # after the names of each case: nobody has them yet

    def guest(self, name):
        return app.test_client().post("/login", json={"name": name + self.tag})

    def account(self, name):
        return app.test_client().post("/register", json={"name": name + self.tag, "password": "secret-pass"})

    def test_a_lookalike_is_taken(self):
        for what, (name, fake) in SAME.items():
            for real, copy in ((name, fake), (fake, name)):
                with self.subTest(what, real=ascii(real), copy=ascii(copy)):
                    self.setUp()
                    self.assertEqual(self.guest(real).status_code, 200)
                    r = self.guest(copy)
                    self.assertEqual((r.status_code, r.get_json()["error"]), (400, "That name is taken"))
                    suggested = app.test_client().post("/login", json={"name": r.get_json()["suggestion"]})
                    self.assertEqual(suggested.status_code, 200)
                    self.assertEqual(self.account(real).status_code, 200)
                    self.assertEqual(self.account(copy).get_json().get("error"), "That name is taken")
                    self.assertEqual(app.test_client().post("/login", json={"name": copy + self.tag, "password": "secret-pass"})
                                     .status_code, 200)          # (however its owner types it)

    def test_other_names_stay_other_names(self):
        for a, b in DIFFERENT:
            with self.subTest(a=ascii(a), b=ascii(b)):
                self.setUp()
                self.assertEqual((self.guest(a).status_code, self.guest(b).status_code), (200, 200))

    def test_a_name_is_shown_as_typed_without_what_nobody_sees(self):
        for typed, shown in (("\u202eD\u200bana \u3164", "Dana"), ("\u042e\u0440\u0438\u0439", "\u042e\u0440\u0438\u0439"),
                             ("\u05d3\u05e0\u05d4", "\u05d3\u05e0\u05d4"), ("Rene\u0301e", "Ren\u00e9e"), ("  Bob   Lee ", "Bob Lee"),
                             ("\U0001f600 Joy", "\U0001f600 Joy")):
            self.setUp()
            self.assertEqual(self.guest(typed).get_json().get("name"), shown + self.tag)

    def test_a_name_of_nothing_visible(self):
        self.tag = ""
        for name in ("\u200b", "\u3164\u2800", " \u202e "):
            for r in (self.guest(name), self.account(name)):
                self.assertEqual((r.status_code, r.get_json()["error"]), (400, "Name is required"))

    def test_a_short_name_that_is_long_inside(self):
        """One character that stands for 18: its key must fit in the database."""
        self.tag = ""
        for r in (self.guest("\ufdfa" * 32), self.account("\ufdfa" * 32)):
            self.assertEqual((r.status_code, r.get_json()["error"]), (400, "Name: at most 32 characters"))
        with app.app_context():
            self.assertTrue(store._free_name("\ufdfa" * 32))                     # (from Google: shortened)


if __name__ == "__main__":
    unittest.main()
