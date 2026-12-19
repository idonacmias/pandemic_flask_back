"""How many may be connected at once, and how large a message may be
(lib/capacity.py), the second part on a real server with real connections.

Run from back/:  python -m unittest tests.test_capacity
"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.name}/test.db"
os.environ["MAIL_MODE"] = "test"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import simple_websocket  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from app import app  # noqa: E402
from lib import capacity  # noqa: E402
from lib.capacity import FULL, NO_LOGIN, TOO_MANY_TABS, Places  # noqa: E402


class PlacesTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.places = Places(max_players=2, tabs=2, keep=60, clock=lambda: self.now)

    def test_full(self):
        self.assertIsNone(self.places.enter("c1", "ann"))
        self.assertIsNone(self.places.enter("c2", "bob"))
        self.assertEqual(self.places.enter("c3", "cat"), FULL)
        self.assertIsNone(self.places.enter("c4", "ann"))            # a second tab is not a second player

    def test_tabs_and_no_login(self):
        self.places.enter("c1", "ann")
        self.places.enter("c2", "ann")
        self.assertEqual(self.places.enter("c3", "ann"), TOO_MANY_TABS)
        self.assertEqual(self.places.enter("c4", None), NO_LOGIN)

    def test_a_dropped_connection_keeps_its_place_for_a_minute(self):
        self.places.enter("c1", "ann")
        self.places.enter("c2", "bob")
        self.places.leave("c1")
        self.now = 59
        self.assertEqual(self.places.refusal("cat"), FULL)
        self.assertIsNone(self.places.refusal("ann"))
        self.now = 61
        self.assertIsNone(self.places.refusal("cat"))

    def test_logging_out_frees_the_place_at_once(self):
        self.places.enter("c1", "ann")
        self.places.enter("c2", "bob")
        self.places.leave("c1", keep=False)
        self.assertIsNone(self.places.enter("c3", "cat"))

    def test_closing_one_of_two_tabs_keeps_the_player_in(self):
        self.places.enter("c1", "ann")
        self.places.enter("c2", "ann")
        self.places.leave("c1")
        self.now = 1000
        self.places.enter("c3", "bob")
        self.assertEqual(self.places.refusal("cat"), FULL)

    def test_a_refused_connection_takes_nothing(self):
        self.places.enter("c1", None)
        self.places.leave("c1")
        self.places.leave("never seen")
        self.assertIsNone(self.places.enter("c2", "ann"))
        self.assertIsNone(self.places.enter("c3", "bob"))


class RealServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = make_server("127.0.0.1", 0, app, threaded=True)
        cls.server.daemon_threads = True
        cls.at = f"127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        capacity.places.__init__(max_players=2, tabs=2, keep=0)
        self.open = []

    def tearDown(self):
        for ws in self.open:
            try:
                ws.close()
            except simple_websocket.ConnectionClosed:
                pass
        capacity.places.__init__()

    def ask(self, path, body=None, cookie=None):
        """(status, the answer, its cookie)"""
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"http://{self.at}{path}", data, {"Content-Type": "application/json"})
        if cookie:
            request.add_header("Cookie", cookie)
        try:
            with urllib.request.urlopen(request, timeout=5) as r:
                return r.status, json.load(r), (r.headers.get("Set-Cookie") or "").split(";")[0]
        except urllib.error.HTTPError as e:
            return e.code, json.load(e), None

    def guest(self, name):
        return self.ask("/login", {"name": name})[2]

    def connect(self, cookie=None):
        """Open a live connection; False if it is refused."""
        try:
            ws = simple_websocket.Client(f"ws://{self.at}/socket.io/?EIO=4&transport=websocket",
                                         headers={"Cookie": cookie} if cookie else None)
        except (simple_websocket.ConnectionError, simple_websocket.ConnectionClosed):
            return False
        self.open.append(ws)
        try:
            return ws if (ws.receive(timeout=5) or "").startswith("0") else False
        except simple_websocket.ConnectionClosed:
            return False

    def test_no_login_no_connection(self):
        self.assertFalse(self.connect())
        self.assertFalse(self.connect("pandemic_session=made-up"))

    def test_full_and_then_a_place(self):
        ann, bob, cat = self.guest("Ann"), self.guest("Bob"), self.guest("Cat")
        first = self.connect(ann)
        self.assertTrue(first)
        self.assertTrue(self.connect(bob))
        self.assertFalse(self.connect(cat))
        self.assertEqual(self.ask("/connection", cookie=cat)[1], {"error": FULL, "max_players": 2})
        first.close()
        for _ in range(50):
            if self.ask("/connection", cookie=cat)[1]["error"] is None:
                break
            time.sleep(0.1)
        self.assertTrue(self.connect(cat))

    def test_a_large_request_is_refused(self):
        status, answer, _ = self.ask("/login", {"name": "x" * 100_000})
        self.assertEqual((status, answer), (413, {"error": "That is too much text"}))

    def test_a_large_live_message_ends_the_connection(self):
        ws = self.connect(self.guest("Ann"))
        ws.send("40")
        with self.assertRaises(simple_websocket.ConnectionClosed):
            ws.send('42["send_message",{"text":"' + "x" * 100_000 + '"}]')
            for _ in range(20):
                ws.receive(timeout=1)


if __name__ == "__main__":
    unittest.main()
