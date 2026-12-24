"""A bug on purpose before every line of the live handlers (lobby_events.py,
lib/game_events.py), one at a time. After each one (lib/door.py, lib/before.py):
  * everything is as it was, or the move was saved already and stays
  * what is saved and what is live are the same game, also after one more move
  * the players were told which of the two it was
  * their pages show the board the server has, and undo still works
A new handler has to be added here: test_every_event_is_here.

Run from back/:  python -m unittest tests.test_faults
"""
import json
import os
import sys
import tempfile
import unittest
from dataclasses import asdict
from unittest import mock

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")]
from database import test_database, log_in_as_guest         # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("faults", _tmp.name)
os.environ["MAIL_MODE"] = "test"           # never real email from the tests (lib/mailer.py)
from app import app, socketio              # noqa: E402  (after DATABASE_URL)
import db as store                         # noqa: E402
import games                               # noqa: E402
import lobby_events                        # noqa: E402
import server_state as live                # noqa: E402
from lib import capacity, door, game_events, limits  # noqa: E402
from lib.event_store import apply_patch    # noqa: E402
from lib.game_actions import MOVES         # noqa: E402

FILES = {lobby_events.__file__, game_events.__file__, capacity.__file__}
TABLES = (live.active_games, live.lobbies, live.open_seats, live.rematches, live.watchers, live.chat_history, games._sent)


class OnPurpose(Exception):
    pass


class Client:
    def __init__(self, name):
        self.http = app.test_client()
        self.name = log_in_as_guest(self.http, name)
        self.io = socketio.test_client(app, flask_test_client=self.http)
        self.id = self.http.get("/me").get_json()["id"]
        self.page = None            # the game as the page has it

    def send(self, event, **data):
        self.io.emit(event, data)
        return self.hear()

    def hear(self):
        """What came in; the page follows the game as front/src/lib/gameSync.js does."""
        messages = [(m["name"], m["args"][0] if isinstance(m["args"], list) and m["args"] else m["args"])
                    for m in self.io.get_received()]
        for name, data in messages:
            if name == "game_update":
                self.page = data
            elif name == "game_patch" and self.page and data["base"] == self.page["version"]:
                self.page = {**apply_patch(self.page, data["changes"]), "version": data["version"]}
            elif name == "game_patch":
                self.page = "missed a change"
        return messages


def plain(value):
    return json.loads(json.dumps(value, default=str))


class FaultsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ann, cls.bob, cls.cat, cls.dan = cls.all = [Client(n) for n in ("Ann", "Bob", "Cat", "Dan")]

    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict(os.environ, {"CRASH_LOUDLY": ""}).start()
        self.report = mock.patch.object(door, "report").start()

    # ── The rooms the events happen in ──────────────────────────────────────

    def waiting(self):
        for table in TABLES:
            table.clear()
        live.undo_stacks._stacks.clear()
        lobby_events._chat_times.clear()
        limits.clear()
        self.ann.send("create_lobby", name="Room", difficulty=4, max_player=3)
        self.room = list(live.lobbies)[-1]
        for c in (self.ann, self.bob):
            c.send("join_lobby", lobby_id=self.room)

    def ready(self):
        self.waiting()
        self.bob.send("set_ready", lobby_id=self.room, ready=True)

    def playing(self, shuffle=5):
        self.ready()
        with mock.patch("games.random.randrange", return_value=shuffle):
            self.ann.send("start_game", lobby_id=self.room)
        for c in (self.ann, self.bob, self.cat):
            c.send("join_game", lobby_id=self.room)

    def moved(self):
        self.playing()
        self.current().send("move_player", lobby_id=self.room, city="Chicago")

    def forecast(self):
        """Someone has just played Forecast."""
        self.playing(shuffle=33)            # (deals it)
        self.seer = next(c for c in self.all for p in self.state()["players"]
                         if c.id == p["id"] and "Forecast" in [card["name"] for card in p["hand"]])
        self.seer.send("play_event", lobby_id=self.room, card="Forecast")

    def bob_away(self):
        self.playing()
        self.bob.send("leave_game", lobby_id=self.room)

    def offered(self):
        self.bob_away()
        self.ann.send("open_seat", lobby_id=self.room, player_id=self.bob.id)

    def over(self):
        self.playing()
        live.active_games[self.room]["game_state"]["status"] = "lost"

    # ────────────────────────────────────────────────────────────────────────

    def state(self):
        return live.active_games[self.room]["game_state"]

    def current(self):
        playing = self.state()["players"][self.state()["current_player"]]["id"]
        return next(c for c in self.all if c.id == playing)

    def everything(self):
        rooms = socketio.server.manager.rooms.get("/", {}).get(self.room, {})
        with app.app_context():
            stored = {w["lobby_id"]: w for w in store.waiting_lobbies()}
            record = store.db.session.get(store.GameRecordModel, self.room)
            door_saved = record and [record.lobby.get("banned") or [], record.lobby.get("closed"), len(record.members)]
        return plain([live.active_games, {k: asdict(v) for k, v in live.lobbies.items()}, live.undo_stacks._stacks,
                      *({k: list(v.items() if isinstance(v, dict) else v) for k, v in table.items() if v}
                        for table in (live.open_seats, live.watchers, live.chat_history)),
                      live.rematches, sorted(rooms), stored, door_saved])

    def last_saved(self):
        """(its number, the state) of the recorded game, or None."""
        with app.app_context():
            record = store.db.session.get(store.GameRecordModel, self.room)
            last = None
            for last in store.game_history(record) if record is not None else ():
                pass
            return last and (last[0].seq, plain(last[1]))

    def break_at(self, client, event, data, skip):
        """Send the event, with a bug before the first line that isn't in
        `skip`. Returns (the line, the messages), or None if there is none."""
        broken = []

        def on_line(frame, what, _):
            line = (os.path.basename(frame.f_code.co_filename), frame.f_lineno)
            if what == "line" and not broken and line not in skip:
                broken.append(line)
                raise OnPurpose
            return on_line

        def on_call(frame, *_):
            code = frame.f_code
            return on_line if code.co_filename in FILES and code.co_name not in ("_error", "_chat_error") \
                and not code.co_name.startswith("<") else None
        sys.settrace(on_call)
        try:
            client.io.emit(event, data)
        finally:
            sys.settrace(None)
        return broken and (broken[0], client.hear())

    def check_every_line(self, scene, who, event, **data):
        tried = set()
        while True:
            scene()
            client = who() if callable(who) else who
            was_playing = self.room in live.active_games and self.state()["status"] == "playing"
            self.report.reset_mock()
            before, saved = self.everything(), self.last_saved() if scene != self.over else None
            found = self.break_at(client, event, {"lobby_id": self.room, **data}, tried)
            if not found:
                break
            line, heard = found
            tried.add(line)
            with self.subTest(event=event, line=f"{line[0]}:{line[1]}"):
                told = [m["msg"] for name, m in heard if name == "game_error"]
                self.assertEqual(self.report.called, bool(told), "told, but not written down (or the other way)")
                now = self.last_saved() if scene != self.over else None
                if not told:                            # (what may fail: the handler went on)
                    self.assertIn(event, ("set_door", "remove_watcher", "take_seat"))
                elif now != saved:                      # the move was saved: it stays
                    self.assertEqual(told, [door.SORRY_SAVED])
                else:                                   # nothing happened
                    self.assertEqual(told, [door.SORRY])
                    self.assertEqual(self.everything(), before)
                if was_playing or (now and not saved):
                    self.check_the_game_goes_on()
        self.assertGreater(len(tried), 1, event)

    def check_the_game_goes_on(self):
        here = set(live.watchers[self.room].values())
        for c in self.all:
            c.hear()
            if c.id in here:
                self.assertEqual(c.page, plain(games.full_update(live.active_games[self.room])), "another board on the page")
        player = self.current()
        player.send("join_game", lobby_id=self.room)
        was = {k: v for k, v in plain(self.state()).items() if k != "log"}
        city = self.state()["cities"][self.state()["players"][self.state()["current_player"]]["city"]]["routes"][0]
        if self.state()["phase"] == "actions" and not self.state().get("pending_forecast"):
            player.send("move_player", lobby_id=self.room, city=city)
            self.assertNotEqual({k: v for k, v in plain(self.state()).items() if k != "log"}, was)
            self.assertEqual(self.last_saved()[1], plain(self.state()), "another game is saved")
            player.send("undo", lobby_id=self.room)
            self.assertEqual({k: v for k, v in plain(self.state()).items() if k != "log"}, was)
        self.assertEqual(self.last_saved()[1], plain(self.state()), "another game is saved")

    def test_waiting_rooms(self):
        ann, bob, cat, dan = self.all
        for scene, who, event, data in (
                (self.waiting, ann, "login", {}),
                (self.waiting, ann, "active", {}),
                (self.waiting, dan, "create_lobby", {"name": "New", "difficulty": 4, "max_player": 2}),
                (self.waiting, cat, "join_lobby", {}),
                (self.waiting, ann, "leave_lobby", {}),
                (self.waiting, bob, "choose_role", {"role": "Medic"}),
                (self.waiting, bob, "set_ready", {"ready": True}),
                (self.waiting, ann, "kick_player", {"player_id": bob.id}),
                (self.ready, ann, "start_game", {})):
            self.check_every_line(scene, who, event, **data)

    def test_around_the_game(self):
        ann, bob, cat, dan = self.all
        for scene, who, event, data in (
                (self.playing, ann, "send_message", {"text": "hi"}),
                (self.playing, dan, "join_game", {}),
                (self.playing, cat, "leave_game", {}),
                (self.playing, ann, "remove_watcher", {"player_id": cat.id}),
                (self.playing, ann, "set_door", {"closed": True}),
                (self.bob_away, ann, "open_seat", {"player_id": bob.id}),
                (self.offered, ann, "close_seat", {"player_id": bob.id}),
                (self.over, ann, "rematch", {})):
            self.check_every_line(scene, who, event, **data)

    def test_moves(self):
        for scene, who, event, data in (
                (self.playing, self.current, "move_player", {"city": "Chicago"}),
                (self.playing, self.current, "pass_turn", {}),
                (self.moved, self.current, "undo", {}),
                (self.forecast, lambda: self.seer, "forecast_peek", {}),
                (self.offered, self.cat, "take_seat", {"player_id": self.bob.id})):
            self.check_every_line(scene, who, event, **data)

    def test_coming_and_going(self):
        self.playing()
        with mock.patch.object(lobby_events, "emit_presence", side_effect=OnPurpose):
            eve = Client("Eve")
            eve.send("join_game", lobby_id=self.room)
            eve.io.disconnect()
        self.assertNotIn(eve.id, [p.player_id for p in live.players.values()])
        self.assertNotIn(eve.id, live.watchers[self.room].values())
        with mock.patch.object(lobby_events, "emit", side_effect=OnPurpose):      # (after they are registered)
            fay = socketio.test_client(app, flask_test_client=eve.http)
        self.assertFalse(fay.is_connected())
        self.assertNotIn(eve.id, [p.player_id for p in live.players.values()])


    def test_every_event_is_here(self):
        """(The moves share one handler.) By the source: the tests may run apart."""
        with open(__file__, encoding="utf-8") as f:
            source = f.read()
        events = set(socketio.server.handlers["/"]) - {"connect", "disconnect"} - (set(MOVES) - {"take_seat"})
        self.assertEqual([e for e in sorted(events) if f', "{e}", {{' not in source], [])


if __name__ == "__main__":
    unittest.main()
