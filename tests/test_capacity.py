"""How many may be connected at once, and how large a message may be
(lib/capacity.py), the second part on a real server with real connections.

Run from back/:  python -m unittest tests.test_capacity
"""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock
from tests.database import test_database   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("capacity", _tmp.name)
os.environ["MAIL_MODE"] = "test"

import simple_websocket  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from app import app, socketio  # noqa: E402
from lib import capacity  # noqa: E402
from lib.capacity import FULL, FULL_ADDRESS, NO_LOGIN, TOO_MANY_TABS, Places  # noqa: E402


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

    def test_after_a_restart_those_who_were_in_go_first(self):
        self.now = capacity.AFTER_START - 1
        self.assertEqual(self.places.enter("c1", "fay", waiting=True), FULL)
        self.assertIsNone(self.places.enter("c2", "ann"))
        self.now = capacity.AFTER_START
        self.assertIsNone(self.places.enter("c3", "fay", waiting=True))

    def test_players_from_one_address(self):
        places = Places(max_players=10, per_address=2, clock=lambda: self.now)
        self.assertIsNone(places.enter("c1", "ann", "1.1.1.1"))
        self.assertIsNone(places.enter("c2", "bob", "1.1.1.1"))
        self.assertEqual(places.enter("c3", "cat", "1.1.1.1"), FULL_ADDRESS)
        self.assertIsNone(places.enter("c4", "bob", "1.1.1.1"))      # bob again
        self.assertIsNone(places.enter("c5", "cat", "2.2.2.2"))
        self.assertIsNone(places.enter("c6", "dan", "2001:db8:1:1::1"))
        self.assertIsNone(places.enter("c7", "eve", "2001:db8:1:1::2"))
        self.assertEqual(places.enter("c8", "fay", "2001:db8:1:1:9::3"), FULL_ADDRESS)     # the same home
        self.assertIsNone(places.enter("c9", "fay", "2001:db8:1:2::1"))


class IdleTest(unittest.TestCase):
    """Ann has been away the longest, then Bob; two places, both taken."""
    def setUp(self):
        self.now = 0
        self.places = Places(max_players=2, keep=60, idle_after=900, answer_in=60, clock=lambda: self.now)
        self.places.enter("a", "ann")
        self.now = 10
        self.places.enter("b", "bob")

    def look_at(self, now, waiting=()):
        self.now = now
        for player in waiting:
            self.assertEqual(self.places.enter("new", player), FULL)
        return self.places.look_around()

    def test_nobody_is_asked_while_nobody_waits(self):
        self.assertEqual(self.look_at(5000), ([], []))

    def test_nobody_is_asked_before_15_minutes(self):
        self.assertEqual(self.look_at(899, ["cat"]), ([], []))

    def test_the_longest_away_is_asked_then_loses_the_place(self):
        self.assertEqual(self.look_at(1000, ["cat"]), (["a"], []))
        self.assertEqual(self.look_at(1030, ["cat"]), ([], []))       # (still time to answer, and Bob isn't needed)
        self.assertEqual(self.look_at(1060, ["cat"]), ([], ["a"]))
        self.assertIsNone(self.places.enter("c", "cat"))
        self.assertEqual(self.places.refusal("ann"), FULL)

    def test_an_answer_keeps_the_place(self):
        self.look_at(1000, ["cat"])
        self.places.active("a")
        self.assertEqual(self.look_at(1060, ["cat"]), (["b"], []))    # Bob is asked instead
        self.places.active("b")
        self.assertEqual(self.look_at(1120, ["cat"]), ([], []))

    def test_as_many_are_asked_as_are_waiting(self):
        self.assertEqual(self.look_at(1000, ["cat", "dan", "eve"]), (["a", "b"], []))

    def test_they_stay_if_the_one_waiting_gave_up(self):
        self.look_at(1000, ["cat"])
        self.assertEqual(self.look_at(1060), ([], []))
        self.assertIsNone(self.places.refusal("ann"))

    def test_a_page_that_reconnects_by_itself_is_still_away(self):
        self.places.leave("a")
        self.now = 30
        self.places.enter("a2", "ann")
        self.assertEqual(self.look_at(905, ["cat"]), (["a2"], []))


class RealServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The other tests' fake clients (socketio.test_client) replace how this
        # process's server sends: real connections need the real way back.
        cls.fakes = {name: vars(socketio.server).pop(name) for name in ("_send_packet", "_send_eio_packet")
                     if name in vars(socketio.server)}
        cls.server = make_server("127.0.0.1", 0, app, threaded=True)
        cls.server.daemon_threads = True
        cls.at = f"127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        vars(socketio.server).update(cls.fakes)

    def setUp(self):
        capacity.places.__init__(max_players=2, tabs=2, keep=0)
        self.open = []

    def tearDown(self):
        for ws in self.open:
            try:
                ws.close()
            except (simple_websocket.ConnectionClosed, OSError):      # (closed already)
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
        _, answer, cookie = self.ask("/login", {"name": name})
        if "suggestion" in answer:             # an earlier test's guest holds it (tests/database.py)
            _, answer, cookie = self.ask("/login", {"name": answer["suggestion"]})
        return cookie

    def connect(self, cookie=None, query=""):
        """Open a live connection; False if it is refused."""
        try:
            ws = simple_websocket.Client(f"ws://{self.at}/socket.io/?EIO=4&transport=websocket{query}",
                                         headers={"Cookie": cookie} if cookie else None)
        except (simple_websocket.ConnectionError, simple_websocket.ConnectionClosed):
            return False
        self.open.append(ws)
        return ws

    def enter(self, cookie):
        """Connect and say hello, as the page does: the server knows the player."""
        ws = self.connect(cookie)
        ws.send("40")
        for _ in range(20):
            if (ws.receive(timeout=2) or "").startswith("40"):
                return ws
        self.fail("the server didn't answer")

    def test_closing_someone_who_is_just_leaving_never_waits(self):
        """Their last messages will never be sent: nobody may wait for that."""
        capacity.places.__init__(max_players=1, keep=0, idle_after=0, answer_in=0)
        self.enter(self.guest("Ann"))
        self.assertFalse(self.connect(self.guest("Bob")))
        connection = next(iter(capacity.places._connections))
        socket = socketio.server.eio.sockets[connection]
        socket.queue.put("never sent")
        with mock.patch.object(socket.queue, "join", side_effect=AssertionError("waits")):
            capacity.free_idle_places(socketio, capacity.places)
            capacity.free_idle_places(socketio, capacity.places)
        self.assertTrue(socket.closed or socket.closing)

    def test_a_new_password_closes_the_connections_and_only_the_new_login_gets_in(self):
        _, _, phone = self.ask("/register", {"name": "Vera", "password": "first-pass"})
        _, _, laptop = self.ask("/login", {"name": "Vera", "password": "first-pass"})
        sockets = [self.enter(phone), self.enter(laptop)]
        status, _, new = self.ask("/account/password", {"old": "first-pass", "new": "second-pass"}, phone)
        self.assertEqual(status, 200)
        for ws in sockets:
            with self.assertRaises(simple_websocket.ConnectionClosed):      # (the page then tries again)
                for _ in range(20):
                    self.assertIsNotNone(ws.receive(timeout=2), "still open")
        self.assertFalse(self.connect(phone))
        self.assertFalse(self.connect(laptop))
        self.assertTrue(self.enter(new))

    def test_no_login_no_connection(self):
        self.assertFalse(self.connect())
        self.assertFalse(self.connect("pandemic_session=made-up"))

    def test_a_waiting_browser_lets_the_others_go_first(self):
        ann = self.guest("Ann")
        self.assertFalse(self.connect(ann, "&waiting=1"))              # (the places are just made)
        self.assertTrue(self.connect(ann))

    def test_full_and_then_a_place(self):
        ann, bob, cat = self.guest("Ann"), self.guest("Bob"), self.guest("Cat")
        first = self.connect(ann)
        self.assertTrue(first)
        self.assertTrue(self.connect(bob))
        self.assertFalse(self.connect(cat))
        self.assertEqual(self.ask("/connection", cookie=cat)[1], {"error": FULL, "max_players": 2, "per_address": 5})
        first.close()
        for _ in range(50):
            if self.ask("/connection", cookie=cat)[1]["error"] is None:
                break
            time.sleep(0.1)
        self.assertTrue(self.connect(cat))

    def test_someone_away_is_asked_and_makes_room(self):
        capacity.places.__init__(max_players=1, keep=0, idle_after=0, answer_in=0)
        ann, bob = self.guest("Ann"), self.guest("Bob")
        ws = self.enter(ann)
        self.assertFalse(self.connect(bob))
        capacity.free_idle_places(socketio, capacity.places)          # asked
        capacity.free_idle_places(socketio, capacity.places)          # no answer
        heard = []
        with self.assertRaises(simple_websocket.ConnectionClosed):
            for _ in range(10):
                heard.append(ws.receive(timeout=2))
        self.assertTrue([m for m in heard if m and "still_here" in m])
        self.assertTrue([m for m in heard if m and "place_given" in m])
        self.assertTrue(self.connect(bob))

    def test_a_large_request_is_refused(self):
        status, answer, _ = self.ask("/login", {"name": "x" * 100_000})
        self.assertEqual((status, answer), (413, {"error": "That is too much text"}))

    def test_a_large_live_message_ends_the_connection(self):
        ws = self.enter(self.guest("Ann"))
        with self.assertRaises(simple_websocket.ConnectionClosed):
            ws.send('42["send_message",{"text":"' + "x" * 100_000 + '"}]')
            for _ in range(20):
                ws.receive(timeout=1)


if __name__ == "__main__":
    unittest.main()
