"""What every answer of the server tells browsers (lib/headers.py), the pages'
too, as they are served in production (lib/serve_front.py).

Run from back/:  python -m unittest tests.test_headers
"""
import os
import tempfile
import unittest
from tests.database import test_database   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("headers", _tmp.name)
os.environ["MAIL_MODE"] = "test"           # never real email from the tests (lib/mailer.py)
os.makedirs(os.path.join(_tmp.name, "pages", "assets"))
for _name, _text in (("index.html", "<p>the game</p>"), ("assets/a.js", "1")):
    with open(os.path.join(_tmp.name, "pages", _name), "w") as _f:
        _f.write(_text)
from app import app                        # noqa: E402  (after the settings)
from werkzeug.test import Client          # noqa: E402
from lib.headers import SafeHeaders       # noqa: E402
from lib.serve_front import FrontAndApi   # noqa: E402
os.environ.pop("DATABASE_URL", None)


class HeadersTest(unittest.TestCase):
    def test_every_answer(self):
        site = Client(SafeHeaders(FrontAndApi(app.wsgi_app, os.path.join(_tmp.name, "pages"))))
        for path, status in (("/", 200), ("/game/some-id", 200), ("/assets/a.js", 200), ("/assets/none.js", 404),
                             ("/api/lobbies", 200), ("/api/me", 401), ("/api/nowhere", 404),
                             ("/api/socket.io/?EIO=4&transport=polling", 401)):
            with self.subTest(path):
                r = site.get(path)
                self.assertEqual(r.status_code, status)
                self.assertEqual(r.headers.getlist("X-Frame-Options"), ["DENY"])
                self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])
                self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(r.headers["Referrer-Policy"], "same-origin")
                r.close()

    def test_the_server_on_its_own(self):
        """(And in production together with the pages: front/e2e, npm run e2e:prod.)"""
        self.assertEqual(app.test_client().get("/lobbies").headers["X-Frame-Options"], "DENY")


if __name__ == "__main__":
    unittest.main()
