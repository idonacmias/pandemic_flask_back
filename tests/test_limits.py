"""How much one person can make (lib/limits.py): players, rooms, moves.

Run from back/:  python -m unittest tests.test_limits
"""
import os
import tempfile
import unittest
from unittest import mock
from tests.database import test_database, log_in_as_guest   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("limits", _tmp.name)
os.environ["MAIL_MODE"] = "test"           # never real email from the tests (lib/mailer.py)
from app import app, socketio              # noqa: E402  (after DATABASE_URL)
import db as store                         # noqa: E402
import server_state as live                # noqa: E402
from lib import limits                     # noqa: E402
os.environ.pop("DATABASE_URL", None)

PLAYERS_WAIT = (429, "Too many new players from your internet connection: try again in an hour")
ROOMS_WAIT = "Too many new rooms: try again in an hour"
ROOMS_WAITING = "You have too many rooms waiting: start or leave one first"
MOVES_WAIT = "Too many moves: take a break, then go on"


class LimitsTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(limits.clear)
        limits.clear()
        # (the tests' own settings are higher: tests/database.py)
        mock.patch.object(limits.new_players, "tries", 30).start()
        mock.patch.object(limits.address_rooms, "tries", 20).start()
        self.names = 0

    def post(self, path, address="10.2.0.1", client=None, **body):
        r = (client or app.test_client()).post(path, json=body, environ_overrides={"REMOTE_ADDR": address})
        return r.status_code, r.get_json().get("error")

    def name(self):
        self.names += 1
        return f"{self._testMethodName[-20:]} {self.names}"

    def player(self, address="10.2.0.1"):
        http = app.test_client()
        log_in_as_guest(http, self.name())
        http.environ_base["REMOTE_ADDR"] = address
        return socketio.test_client(app, flask_test_client=http), http.get("/me").get_json()["id"]

    def heard(self, io, *names):
        return [m["args"][0]["msg"] for m in io.get_received() if m["name"] in (names or ("error",))]

    def create(self, io):
        """(the new room or None, the error or None)"""
        before = set(live.lobbies)
        io.emit("create_lobby", {"name": "Room", "difficulty": 4, "max_player": 2})
        return next(iter(set(live.lobbies) - before), None), next(iter(self.heard(io)), None)

    def test_old_counts_are_forgotten(self):
        """Also of a key that never comes again (names tried at the login)."""
        with mock.patch("lib.limits.time.monotonic", return_value=1000) as now:
            limit = limits.FailureLimit(tries=5, window=100)
            for i in range(300):
                now.return_value = 1000 + i
                limit.failed(f"name {i}")
            self.assertLess(len(limit.failures), 210)
            limit.failed("busy"), limit.failed("busy")
            now.return_value += 99
            limit.failed("another")
            self.assertEqual(len(limit.failures["busy"]), 2)                 # still counted

    # ── players ──

    def test_the_defaults(self):
        self.assertEqual((limits.NEW_PLAYERS, limits.ROOMS_PER_ADDRESS), (30, 20))

    def test_new_guests_and_accounts_count_together(self):
        for i in range(30):
            if i % 2:
                self.assertEqual(self.post("/login", name=self.name())[0], 200)
            else:
                self.assertEqual(self.post("/register", name=self.name(), password="secret-pass")[0], 200)
        with app.app_context():
            before = store.PlayerModel.query.count()
        self.assertEqual(self.post("/login", name=self.name()), PLAYERS_WAIT)
        self.assertEqual(self.post("/register", name=self.name(), password="secret-pass"), PLAYERS_WAIT)
        with app.app_context():
            self.assertEqual(store.PlayerModel.query.count(), before)
        self.assertEqual(self.post("/login", "10.2.0.2", name=self.name())[0], 200)          # another home

    def test_only_new_players_count(self):
        mine, name = app.test_client(), self.name()
        self.assertEqual(self.post("/login", client=mine, name=name)[0], 200)
        for _ in range(40):
            self.assertEqual(self.post("/login", client=mine, name=self.name())[0], 200)     # renames
            self.assertEqual(self.post("/login", name="")[0], 400)                           # refused
        account = self.name()
        for _ in range(28):
            self.assertEqual(self.post("/login", name=self.name())[0], 200)
        self.assertEqual(self.post("/register", client=mine, name=account, password="secret-pass")[0], 200)   # the guest
        self.assertEqual(self.post("/login", name=self.name())[0], 200)                      # the 30th
        self.assertEqual(self.post("/login", name=self.name()), PLAYERS_WAIT)
        self.assertEqual(self.post("/login", name=account, password="secret-pass")[0], 200)  # logging in: always

    def test_an_account_playing_as_guest_again_and_again(self):
        """(Each time a new guest.)"""
        client = app.test_client()
        for i in range(30):
            self.assertEqual(self.post("/register", client=client, name=self.name(), password="secret-pass")[0], 200)
        self.assertEqual(self.post("/login", client=client, name=self.name()), PLAYERS_WAIT)
        self.assertEqual(client.get("/me").status_code, 200)                                 # still logged in

    # ── rooms ──

    def test_three_rooms_waiting(self):
        io, _ = self.player()
        rooms = [self.create(io)[0] for _ in range(3)]
        self.assertNotIn(None, rooms)
        self.assertEqual(self.create(io), (None, ROOMS_WAITING))
        other, _ = self.player()
        self.assertIsNotNone(self.create(other)[0])                       # someone else's don't count
        io.emit("join_lobby", {"lobby_id": rooms[0]})
        io.emit("leave_lobby", {"lobby_id": rooms[0]})
        io.get_received()
        self.assertIsNotNone(self.create(io)[0])

    def make_and_drop(self, io, times):
        for _ in range(times):
            room, error = self.create(io)
            self.assertIsNone(error)
            del live.lobbies[room]

    def test_ten_new_rooms_an_hour(self):
        io, _ = self.player()
        self.make_and_drop(io, 10)
        self.assertEqual(self.create(io), (None, ROOMS_WAIT))
        other, _ = self.player("10.2.0.9")
        self.assertIsNotNone(self.create(other)[0])

    def test_twenty_from_one_address(self):
        for _ in range(4):
            self.make_and_drop(self.player()[0], 5)
        self.assertEqual(self.create(self.player()[0]), (None, ROOMS_WAIT))
        self.assertIsNotNone(self.create(self.player("10.2.0.9")[0])[0])

    def test_a_refused_room_is_not_counted(self):
        io, _ = self.player()
        for _ in range(30):
            io.emit("create_lobby", {"name": "", "difficulty": 4, "max_player": 2})
        io.get_received()
        self.assertIsNotNone(self.create(io)[0])

    # ── games ──

    def game(self):
        (ann, ann_id), (bob, bob_id) = self.player(), self.player()
        room, _ = self.create(ann)
        for io in (ann, bob):
            io.emit("join_lobby", {"lobby_id": room})
        bob.emit("set_ready", {"lobby_id": room, "ready": True})
        ann.emit("start_game", {"lobby_id": room})
        state = live.active_games[room]["game_state"]
        turn = state["players"][state["current_player"]]["id"]
        ann.get_received(), bob.get_received()
        return room, (ann, ann_id) if turn == ann_id else (bob, bob_id)

    def test_a_rematch_is_a_new_room_too(self):
        room, (io, player_id) = self.game()
        live.active_games[room]["game_state"]["status"] = "lost"
        for _ in range(10):
            limits.player_rooms.failed(player_id)
        before = set(live.lobbies)
        io.emit("rematch", {"lobby_id": room})
        self.assertEqual(self.heard(io, "game_error"), [ROOMS_WAIT])
        self.assertEqual(set(live.lobbies), before)
        limits.clear()
        io.emit("rematch", {"lobby_id": room})
        new = set(live.lobbies) - before
        self.assertEqual(len(new), 1)
        for _ in range(10):
            limits.player_rooms.failed(player_id)
        io.get_received()
        io.emit("rematch", {"lobby_id": room})                            # the room is there: just go in
        self.assertEqual([m["args"][0]["room"] for m in io.get_received() if m["name"] == "rematch_room"], list(new))

    def test_moves_and_undos(self):
        room, (io, player_id) = self.game()
        mock.patch.object(limits.moves, "tries", 5).start()
        state = lambda: live.active_games[room]
        for i in range(5):
            io.emit("undo" if i % 2 else "move_player", {"lobby_id": room, **({} if i % 2 else {"city": "Chicago"})})
            self.assertEqual(self.heard(io, "game_error"), [])
        seq = state()["seq"]
        for event in ("undo", "move_player"):
            io.emit(event, {"lobby_id": room, "city": "Atlanta"})
            self.assertEqual(self.heard(io, "game_error"), [MOVES_WAIT])
        self.assertEqual(state()["seq"], seq)                              # nothing was saved
        limits.clear()
        io.emit("undo", {"lobby_id": room})
        self.assertEqual(state()["seq"], seq + 1)

    def test_moves_against_the_rules_do_not_count(self):
        room, (io, player_id) = self.game()
        for _ in range(3):
            io.emit("move_player", {"lobby_id": room, "city": "Nowhere"})
        self.assertFalse(limits.moves.failures)
        self.assertEqual(limits.moves.tries, 1000)


if __name__ == "__main__":
    unittest.main()
