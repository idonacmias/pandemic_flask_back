"""Junk from outside: thousands of random messages, the same ones every run.
After each one:
  1. nothing crashed (tests/database.py: a bug in a handler raises here)
  2. if it was refused, nothing changed: not the database, not the live games
  3. if it was accepted, nothing strange was saved: the junk is marked, and
     the mark may be in no table (all of them are searched, new ones too)
and at the end 4. the server still works.

Run from back/:  [JUNK_SEED=1] python -m unittest tests.test_junk
(JUNK_SEED: other messages than every time)
"""
import hashlib
import json
import os
import random
import re
import sys
import tempfile
import unittest
from dataclasses import asdict, dataclass
from unittest import mock

from sqlalchemy import MetaData

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")]
from database import test_database, log_in_as_guest         # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("junk", _tmp.name)
os.environ["MAIL_MODE"] = "test"           # never real email from the tests (lib/mailer.py)
from app import app, socketio              # noqa: E402  (after DATABASE_URL)
import db as store                         # noqa: E402
import lobby_events                        # noqa: E402
from lib import limits                    # noqa: E402
import routes                              # noqa: E402
import server_state                        # noqa: E402
from lib import door, forms                # noqa: E402

EVENTS = sorted(set(socketio.server.handlers["/"]) - {"connect", "disconnect"})      # (new ones too)
FORMS = ["/login", "/register", "/account/password", "/account/email", "/account/email/confirm", "/account/google",
         "/password/forgot", "/password/reset"]
FREE = ("name", "email", "text")                       # what people type: may be saved, but short and whole
SECRET = ("password", "old", "new")                    # may never be saved as they are
FIELDS = ("lobby_id player_id as_player city card cards color order pawn_id remove_city infection_card move_type accept "
          "direction seat role ready difficulty max_player multi_role private tutorial unlimited_undo closed covered_by "
          "code lang").split() + [*FREE, *SECRET]


class Client:
    def __init__(self, name):
        self.http = app.test_client()
        self.name = log_in_as_guest(self.http, name)
        self.io = socketio.test_client(app, flask_test_client=self.http)
        self.id = self.http.get("/me").get_json()["id"]

    def send(self, event, data):
        """True if it was refused."""
        self.io.get_received()
        self.io.emit(event, data)
        self.heard = self.io.get_received()
        return any(m["name"] in ("error", "game_error", "game_closed") for m in self.heard)


tables = MetaData()


def rows():
    """Every row of every table, as text."""
    with app.app_context():
        if not tables.tables:                     # (all there are in the database, not only those the code knows)
            tables.reflect(store.db.engine)
        return [repr(tuple(row)) for table in tables.sorted_tables
                for row in store.db.session.execute(table.select())]


def live():
    return json.dumps([server_state.active_games, {k: asdict(v) for k, v in server_state.lobbies.items()}],
                      sort_keys=True, default=str)


class JunkTest(unittest.TestCase):
    def setUp(self):
        self.random = random.Random(int(os.environ.get("JUNK_SEED") or 2026))
        self.number = 0

    def junk(self, field):
        self.number += 1
        mark = ("FREE" if field in FREE else "SECRET" if field in SECRET else "JUNK") + f"-{self.number}-"
        return self.random.choice([             # (mostly a believable text, the rest is extreme)
            None, "", True, 0, -1, 7, 1e308, float("inf"), [], {}, [[]], *[mark] * 8, mark + "x" * 150, mark + "x" * 9000,
            mark + "\0", mark + "\ud800", [mark], [mark] * 5000, {"a": mark}, {mark: [mark]}])

    def message(self, good, fields=None):
        """With `fields`: a message as it should be, with junk riding on it.
        Without: some of the fields there are, mostly junk."""
        r = self.random
        if fields is not None:
            data = {f: r.choice(good[f]) for f in fields if f in good}
            for f in r.sample([f for f in FIELDS if f not in fields and f != "as_player"], 3):
                data[f] = self.junk(f)
            data[f"JUNK-field-{self.number}"] = "JUNK-extra" + "x" * 2000
            return data
        if r.random() < 0.04:
            return r.choice([None, "JUNK-text", 5, [], ["JUNK-list"], True])
        data = {f: (r.choice(good[f]) if f in good and r.random() < 0.6 else self.junk(f)) for f in FIELDS if r.random() < 0.25}
        data[f"JUNK-field-{self.number}"] = "JUNK-extra"
        return data

    def check(self, what, refused, before):
        if refused:
            self.assertEqual((rows(), live()), before, f"refused, but something changed: {what}")

    def check_saved(self):
        text = "\n".join(rows())
        self.assertEqual(re.findall(r".{0,60}JUNK-.{0,30}", text)[:3], [])
        self.assertEqual(re.findall(r".{0,60}SECRET-.{0,30}", text)[:3], [])
        self.assertEqual([m for m in re.findall(r"free-\d+-x*", text, re.IGNORECASE) if len(m) > 254], [])
        self.assertNotIn("\\x00", text)
        self.assertNotIn("\\ud800", text)

    def new_game(self, ann, bob):
        limits.clear()
        with mock.patch.object(limits, "ROOMS_WAITING", 10 ** 6):        # (the junk made rooms of hers too)
            ann.send("create_lobby", {"name": "Game", "difficulty": 4, "max_player": 4})
        made = [m["args"][0] for m in ann.heard if m["name"] in ("lobby_created", "error")]
        self.assertIn("id", made[0], made)
        room = made[0]["id"]
        for c in (ann, bob):
            c.send("join_lobby", {"lobby_id": room})
        bob.send("set_ready", {"lobby_id": room, "ready": True})
        with mock.patch("games.random.randrange", return_value=self.random.randrange(1000)):     # the shuffle
            ann.send("start_game", {"lobby_id": room})
        return room

    def test_junk_live_messages(self):
        ann, bob = Client("Ann"), Client("Bob")
        self.junk_in_a_waiting_room()                                    # (first: the database is small)
        rooms, refused, happened = [], 0, []
        for i in range(1000):
            if not rooms or server_state.active_games[rooms[-1]]["game_state"]["status"] != "playing":
                rooms.append(self.new_game(ann, bob))                    # (the last one was lost)
            room = rooms[-1]
            state = server_state.active_games[room]["game_state"]
            here = state["cities"][state["players"][state["current_player"]]["city"]]
            good = {"lobby_id": [room] * 8 + rooms, "player_id": [ann.id, bob.id], "seat": [bob.id],
                    "city": here["routes"], "color": ["Red", "Blue"], "card": [c["name"] for c in state["players"][0]["hand"]] or ["x"],
                    "role": ["Medic"], "difficulty": [4], "max_player": [2], "ready": [True], "closed": [False, True],
                    "direction": ["give"], "move_type": ["driving"]}
            event, sender, fields = self.random.choice(EVENTS), self.random.choice([ann, bob]), None
            if i % 2:                                                    # the one whose turn it is, a real move
                event = {"infect": "infect_cities", "discard": "discard_card", "epidemic_pause": "continue_drawing"}.get(
                    state["phase"], self.random.choice(["move_player", "move_player", "treat_disease", "pass_turn"]))
                acting = state["pending_discard"] if state["phase"] == "discard" else state["players"][state["current_player"]]["id"]
                sender = ann if acting == ann.id else bob
                good["card"] = [c["name"] for c in next(p for p in state["players"] if p["id"] == acting)["hand"]] or ["x"]
                fields = {"move_player": ["city", "move_type"], "discard_card": ["card"]}.get(event, []) + ["lobby_id"]
                good["lobby_id"] = [room]
                sender.send("join_game", {"lobby_id": room})
            data = self.message(good, fields)
            before = (rows(), live()) if i % 5 == 0 else None            # (slow: not every time)
            lobby_events._chat_times.clear()                             # (its limit goes by the clock)
            was_refused = sender.send(event, data)
            refused += was_refused
            happened.append((event, was_refused, state["log"][0]))
            if before:
                self.check((event, str(data)[:300]), was_refused, before)
        self.junk_for_every_event(ann, rooms[-1])
        self.check_saved()
        self.assertGreater(refused, 300)
        self.assertGreater(1000 - refused, 100)                         # (both kinds were really tried)
        moves = sum(server_state.active_games[room]["seq"] for room in rooms)
        self.assertGreater(moves, 100)                                  # (real moves too, with junk on them)
        print(f"junk: {refused} refused, {moves} moves in {len(rooms)} games, "
              f"the same every run: {hashlib.sha256(repr(happened).encode()).hexdigest()[:12]}")
        self.assert_it_still_works()

    def junk_for_every_event(self, client, room):
        """Messages that aren't even a form, and ids that can't be ids."""
        for event in EVENTS:
            for junk in (None, "JUNK-text", 5, True, [], ["JUNK-list"]):
                client.send(event, junk)
            for field in ("lobby_id", "player_id", "as_player"):
                for junk in (["JUNK-id"], {}, {"a": 1}, 7):
                    client.send(event, {field: junk})
                    client.send(event, {"lobby_id": room, field: junk})
        self.assertTrue(client.io.is_connected())

    def junk_in_a_waiting_room(self):
        """Its own events, as they should be but for one field."""
        cat, dan = Client("Cat"), Client("Dan")
        cat.send("create_lobby", {"name": "Waiting", "difficulty": 4, "max_player": 4})
        room = list(server_state.lobbies)[-1]
        for c in (cat, dan):
            self.assertFalse(c.send("join_lobby", {"lobby_id": room}))
        for i in range(150):
            event, field = self.random.choice([("choose_role", "role"), ("set_ready", "ready"), ("kick_player", "player_id"),
                                               ("send_message", "text"), ("create_lobby", "difficulty"), ("create_lobby", "max_player")])
            data = {"lobby_id": room, "name": "Room", "difficulty": 4, "max_player": 2, field: self.junk(field)}
            before = (rows(), live())
            lobby_events._chat_times.clear()
            limits.clear()
            self.check((event, str(data)[:300]), self.random.choice([cat, dan]).send(event, data), before)
        self.assertEqual(server_state.lobbies[room].members, [cat.id, dan.id])

    def test_junk_forms(self):
        refused = 0
        for i in range(160):
            routes.clear_login_limits()
            routes.reset_limit.failures.clear()
            routes.account_mail.limit.sent.clear()
            client = app.test_client()
            if i % 2:
                client.post("/register", json={"name": f"Owner {i % 8}", "password": "SECRET-right"})
                client.post("/login", json={"name": f"Owner {i % 8}", "password": "SECRET-right"})
            good = {"name": [f"Owner {i % 8}"], "password": ["SECRET-right"], "old": ["SECRET-right"],
                    "email": [f"free{i}@example.com"], "lang": ["he"]}
            path, fields = self.random.choice(FORMS), None
            if i % 2:                                                    # (logged in)
                path, fields = self.random.choice([("/login", ["name", "password"]), ("/account/email", ["email", "password", "lang"]),
                                                   ("/account/password", ["old", "new"]), ("/password/forgot", ["name"])])
            good["new"] = good["old"]
            data = self.message(good, fields)
            before = (rows(), live())
            r = client.post(path, data=json.dumps(data), content_type="application/json")
            self.assertLess(r.status_code, 500, (path, data))
            refused += r.status_code >= 400
            self.check((path, str(data)[:300]), r.status_code >= 400, before)
        self.check_saved()
        self.assertGreater(refused, 40)
        self.assertGreater(160 - refused, 40)
        for path in ("/player/%00", "/replay/%00", "/shared/%00", "/game/%00/stats"):
            self.assertEqual(app.test_client().get(path).status_code, 404)
        self.assert_it_still_works()

    def assert_it_still_works(self):
        dan = Client("Dan")
        self.assertFalse(dan.send("create_lobby", {"name": "After", "difficulty": 4, "max_player": 2}))
        room = list(server_state.lobbies)[-1]
        self.assertFalse(dan.send("join_lobby", {"lobby_id": room}))
        self.assertFalse(dan.send("start_game", {"lobby_id": room}))
        self.assertFalse(dan.send("move_player", {"lobby_id": room, "city": "Chicago"}))
        self.assertEqual(server_state.active_games[room]["game_state"]["players"][0]["city"], "Chicago")


class DoorTest(unittest.TestCase):
    """A bug of ours, halfway through: put back, written down, and the player
    told, without the details."""
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict(os.environ, {"CRASH_LOUDLY": ""}).start()
        self.report = mock.patch.object(door, "report").start()

    def test_a_bug_in_a_request(self):
        with mock.patch.object(store, "guest_login", side_effect=KeyError("secret detail")):
            r = app.test_client().post("/login", json={"name": "Ann"})
        self.assertEqual((r.status_code, r.get_json()), (500, {"error": door.SORRY}))
        self.report.assert_called_once()
        self.assertEqual(app.test_client().get("/nothing-here").status_code, 404)     # (not a bug)


class FormsTest(unittest.TestCase):
    def test_kinds(self):
        @dataclass
        class Form:
            city: str | None = None
            typed: str | None = forms.free_text(10)
            many: list[str] | None = None
            yes: bool = False
            number: int | None = None
        self.assertEqual(forms.read(Form, {"city": "Sao Paolo", "typed": "שלום 👋\n", "many": ["a"], "yes": True, "number": "4", "junk": 1}),
                         Form("Sao Paolo", "שלום 👋\n", ["a"], True, 4))
        self.assertEqual(forms.saved(forms.read(Form, {"city": "", "typed": ""})), {"typed": "", "yes": False})
        for bad in ({"city": 5}, {"city": "x" * 101}, {"city": "a\nb"}, {"typed": "x" * 11}, {"typed": "\0"}, {"typed": "\ud800"},
                    {"many": "a"}, {"many": ["a"] * 21}, {"many": [1]}, {"yes": "no"}, {"yes": []}, {"number": True},
                    {"number": float("inf")}, {"number": 10 ** 12}, {"number": "four"}, [], "text", None):
            with self.assertRaises(forms.BadForm, msg=bad):
                forms.read(Form, bad)


if __name__ == "__main__":
    unittest.main()
