"""Rooms and who is at the table: private rooms, the ready check, kicking,
watching a game, playing for an absent player, taking over a seat, rematch.
Run from back/:  python -m tools.run_tests"""
import os
import tempfile
import time
import unittest
from tests.database import test_database, POSTGRES, log_in_as_guest   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("rooms", _tmp.name)
os.environ["MAIL_MODE"] = "test"           # never real email from the tests (lib/mailer.py)
from app import app, socketio            # noqa: E402  (after DATABASE_URL)
import db as store                        # noqa: E402
import server_state                       # noqa: E402
import lobby_events                       # noqa: E402
import games                              # noqa: E402
import replay as replays                  # noqa: E402
from tools.verify_games import verify_record  # noqa: E402
os.environ.pop("DATABASE_URL", None)


class Client:
    def __init__(self, name):
        self.http = app.test_client()
        self.name = log_in_as_guest(self.http, name)
        self.io = socketio.test_client(app, flask_test_client=self.http)
        self.id = self.http.get("/me").get_json()["id"]

    def emit(self, event, **data):
        self.io.emit(event, data)

    def received(self, name):
        """The payloads of `name` received since the last call (and drop the rest)."""
        return [m["args"][0] for m in self.io.get_received() if m["name"] == name]


def new_room(host, private=False):
    host.emit("create_lobby", name="Table", difficulty=4, max_player=4, private=private)
    room = host.received("lobby_created")[0]["id"]
    host.emit("join_lobby", lobby_id=room)
    return room


def started_game(host, *others, private=False):
    room = new_room(host, private)
    for c in others:
        c.emit("join_lobby", lobby_id=room)
        c.emit("set_ready", lobby_id=room, ready=True)
    host.emit("start_game", lobby_id=room)
    for c in (host, *others):
        c.emit("join_game", lobby_id=room)
        c.io.get_received()
    return room


def state(room):
    return server_state.active_games[room]["game_state"]


def current(room):
    s = state(room)
    return s["players"][s["current_player"]]


class RoomTests(unittest.TestCase):
    def test_private_rooms_are_listed_only_for_their_members(self):
        ann, bob = Client("Ann"), Client("Bob")
        room = new_room(ann, private=True)
        ids = lambda c: [lob["lobby_id"] for lob in c.http.get("/lobbies").get_json()]
        self.assertIn(room, ids(ann))
        self.assertNotIn(room, ids(bob))
        self.assertNotIn(room, [lob["lobby_id"] for lob in bob.received("lobbies_updated")[-1]])
        # ... but the link works
        info = bob.http.get(f"/lobby/{room}").get_json()
        self.assertEqual((info["name"], info["started"], info["member"]), ("Table", False, False))
        bob.emit("join_lobby", lobby_id=room)
        self.assertIn(room, ids(bob))

    def test_a_private_room_is_listed_for_its_creator_before_they_enter(self):
        """Between "create" and "join" a list sent for anyone else's move must
        have it: the room page leaves a room missing from the list."""
        ann, other = Client("Ann"), Client("Other")
        ann.emit("create_lobby", name="Mine", difficulty=4, max_player=4, private=True)
        room = ann.received("lobby_created")[0]["id"]
        new_room(other)                                            # someone else's move: a new list for all
        self.assertIn(room, [lob["lobby_id"] for lob in ann.received("lobbies_updated")[-1]])
        self.assertNotIn(room, [lob["lobby_id"] for lob in other.received("lobbies_updated")[-1]])

    def test_the_game_starts_when_everyone_is_ready(self):
        ann, bob = Client("Ann"), Client("Bob")
        room = new_room(ann)
        bob.emit("join_lobby", lobby_id=room)
        ann.emit("start_game", lobby_id=room)
        self.assertIn("Bob", ann.received("game_error")[0]["msg"])
        self.assertNotIn(room, server_state.active_games)
        bob.emit("set_ready", lobby_id=room, ready=True)
        self.assertEqual(ann.received("room_state")[-1]["ready"], [bob.id])
        ann.emit("start_game", lobby_id=room)
        self.assertIn(room, server_state.active_games)

    def test_the_host_can_remove_a_player_who_cannot_come_back(self):
        ann, bob, cid = Client("Ann"), Client("Bob"), Client("Cid")
        room = new_room(ann)
        bob.emit("join_lobby", lobby_id=room)
        cid.emit("kick_player", lobby_id=room, player_id=bob.id)        # not the host
        self.assertIn(bob.id, server_state.lobbies[room].members)
        ann.emit("kick_player", lobby_id=room, player_id=bob.id)
        self.assertNotIn(bob.id, server_state.lobbies[room].members)
        self.assertEqual(bob.received("kicked")[0]["lobby_id"], room)
        bob.emit("join_lobby", lobby_id=room)
        self.assertIn("removed", bob.received("error")[0]["msg"])
        self.assertNotIn(bob.id, server_state.lobbies[room].members)


    def test_the_game_does_not_start_without_a_ready_player_who_is_refreshing(self):
        ann, bob = Client("Ann"), Client("Bob")
        room = new_room(ann)
        bob.emit("join_lobby", lobby_id=room)
        bob.emit("set_ready", lobby_id=room, ready=True)
        bob.io.disconnect()
        ann.emit("start_game", lobby_id=room)
        self.assertIn(f"come back: {bob.name}", ann.received("game_error")[0]["msg"])
        self.assertNotIn(room, server_state.active_games)
        bob.io = socketio.test_client(app, flask_test_client=bob.http)
        bob.emit("join_lobby", lobby_id=room)
        ann.emit("start_game", lobby_id=room)
        self.assertEqual({p["name"] for p in state(room)["players"]}, {ann.name, bob.name})

    def test_a_stranger_cannot_close_a_room_its_creator_is_about_to_enter(self):
        ann, dan = Client("Ann"), Client("Dan")
        ann.emit("create_lobby", name="New", difficulty=4, max_player=2)
        room = ann.received("lobby_created")[0]["id"]
        dan.emit("leave_lobby", lobby_id=room)
        self.assertIn(room, server_state.lobbies)
        ann.emit("leave_lobby", lobby_id=room)                      # she may
        self.assertNotIn(room, server_state.lobbies)


class LeavingTests(unittest.TestCase):
    """A closed connection leaves its waiting rooms only if it doesn't come
    back within lobby_events.LEAVE_GRACE (shortened here)."""

    def setUp(self):
        self._grace = lobby_events.LEAVE_GRACE
        lobby_events.LEAVE_GRACE = 0.2

    def tearDown(self):
        lobby_events.LEAVE_GRACE = self._grace

    def reconnect(self, client):
        client.io.disconnect()
        client.io = socketio.test_client(app, flask_test_client=client.http)

    def room(self, room):
        return server_state.lobbies.get(room)

    def test_a_refresh_keeps_the_place_and_the_host(self):
        ann, bob = Client("Ann"), Client("Bob")
        room = new_room(ann)
        bob.emit("join_lobby", lobby_id=room)
        bob.emit("set_ready", lobby_id=room, ready=True)
        self.reconnect(ann)                                 # the host refreshes the page
        ann.emit("join_lobby", lobby_id=room)
        self.reconnect(bob)
        bob.emit("join_lobby", lobby_id=room)
        time.sleep(0.5)                                     # past the grace period
        self.assertEqual(self.room(room).creator_id, ann.id)
        self.assertEqual(self.room(room).members, [ann.id, bob.id])

    def test_gone_for_good_leaves_and_an_empty_room_goes(self):
        ann, bob = Client("Ann"), Client("Bob")
        room = new_room(ann)
        bob.emit("join_lobby", lobby_id=room)
        ann.io.disconnect()
        self.assertEqual(self.room(room).creator_id, ann.id)        # not yet
        time.sleep(0.5)
        self.assertEqual((self.room(room).creator_id, self.room(room).members), (bob.id, [bob.id]))
        bob.io.disconnect()
        time.sleep(0.5)
        self.assertIsNone(self.room(room))
        with app.app_context():
            self.assertIsNone(store.db.session.get(store.WaitingLobbyModel, room))

    def test_a_room_its_creator_never_entered_goes_with_them(self):
        ann = Client("Ann")
        ann.emit("create_lobby", name="Never entered", difficulty=4, max_player=2)
        room = ann.received("lobby_created")[0]["id"]
        ann.io.disconnect()
        time.sleep(0.5)
        self.assertIsNone(self.room(room))

    def test_after_a_restart_players_who_do_not_return_leave_the_room(self):
        ann, bob = Client("Ann"), Client("Bob")
        room = new_room(ann)
        bob.emit("join_lobby", lobby_id=room)
        server_state.players.clear()                        # as after a restart: no connections
        grace, lobby_events.RESTART_GRACE = lobby_events.RESTART_GRACE, 0.2
        try:
            lobby_events.forget_absent_players(app, socketio)
            bob.io = socketio.test_client(app, flask_test_client=bob.http)
            time.sleep(0.5)
        finally:
            lobby_events.RESTART_GRACE = grace
        self.assertEqual((self.room(room).creator_id, self.room(room).members), (bob.id, [bob.id]))


class TableTests(unittest.TestCase):
    def setUp(self):
        self.ann, self.bob, self.dan = Client("Ann"), Client("Bob"), Client("Dan")
        self.room = started_game(self.ann, self.bob)

    def test_anyone_can_watch_and_chat_but_not_play(self):
        dan, room = self.dan, self.room
        dan.emit("join_game", lobby_id=room)
        self.assertEqual(dan.received("game_update")[0]["lobby_id"], room)
        presence = self.ann.received("presence")[-1]
        self.assertEqual(presence["spectators"], [self.dan.name])
        self.assertCountEqual(presence["online"], [self.ann.id, self.bob.id])
        dan.emit("send_message", lobby_id=room, text="go team")
        self.assertEqual(self.ann.received("new_message")[0]["user_name"], f"{self.dan.name} (watching)")
        dan.emit("pass_turn", lobby_id=room)
        self.assertIn("not in this game", dan.received("game_error")[0]["msg"])

    def test_a_chat_message_has_at_most_200_characters(self):
        self.ann.emit("send_message", lobby_id=self.room, text="x" * 200)
        self.assertEqual(len(self.bob.received("new_message")), 1)
        self.ann.emit("send_message", lobby_id=self.room, text="x" * 201)
        self.assertEqual(self.bob.received("new_message"), [])

    def sees(self, who, room):
        """Can they see the game: on its page, with its chat, and over HTTP?"""
        who.io.get_received()
        who.emit("join_game", lobby_id=room)
        got = {m["name"] for m in who.io.get_received()}
        page = "game_update" in got
        self.assertEqual("chat_history" in got, page)
        self.assertEqual(who.http.get(f"/get_game/{room}").status_code, 200 if page else 403)
        return page

    def test_a_private_game_is_for_its_players(self):
        ann, bob, eve = self.ann, self.bob, Client("Eve")
        room = started_game(ann, bob, private=True)
        self.assertTrue(self.sees(bob, room))
        self.assertFalse(self.sees(eve, room))
        self.assertEqual(app.test_client().get(f"/get_game/{room}").status_code, 401)
        ann.io.get_received()
        eve.emit("send_message", lobby_id=room, text="hi")
        ann.emit("send_message", lobby_id=room, text="just us")
        self.assertEqual([m["text"] for m in ann.received("new_message")], ["just us"])
        self.assertEqual(eve.received("new_message"), [])
        for event in ("set_door", "remove_watcher"):                        # not hers to open
            eve.emit(event, lobby_id=room, closed=False, player_id=ann.id)
        self.assertFalse(self.sees(eve, room))
        bob.emit("set_door", lobby_id=room, closed=False)                   # the players can
        self.assertTrue(self.sees(eve, room))

    def test_throwing_a_watcher_out(self):
        dan, eve, room = self.dan, Client("Eve"), self.room
        self.assertTrue(self.sees(dan, room) and self.sees(eve, room))
        self.ann.emit("remove_watcher", lobby_id=room, player_id=self.bob.id)      # a player is no watcher
        self.assertEqual(self.ann.received("game_error")[-1]["msg"], "You can't remove that player")
        self.bob.emit("remove_watcher", lobby_id=room, player_id=dan.id)
        self.assertEqual(dan.received("game_closed")[0]["msg"], "The players removed you from this game")
        self.assertEqual(self.ann.received("presence")[-1]["spectators"], [eve.name])
        current(room) and self.ann.emit("send_message", lobby_id=room, text="gone?")
        self.assertEqual(dan.received("new_message"), [])                          # hears nothing more
        self.assertFalse(self.sees(dan, room))
        self.assertTrue(self.sees(eve, room))
        listed = {c: next(x for x in c.http.get("/lobbies").get_json() if x["lobby_id"] == room)["can_enter"] for c in (dan, eve, self.ann)}
        self.assertEqual(list(listed.values()), [False, True, True])

    def test_closing_the_door_sends_every_watcher_out(self):
        dan, eve, room = self.dan, Client("Eve"), self.room
        self.assertTrue(self.sees(dan, room) and self.sees(eve, room))
        self.ann.emit("set_door", lobby_id=room, closed=True)
        for c in (dan, eve):
            self.assertEqual(len(c.received("game_closed")), 1)
            self.assertFalse(self.sees(c, room))
        self.assertTrue(self.sees(self.bob, room))
        self.assertTrue(eve.http.get(f"/lobby/{room}").get_json()["closed"])
        self.assertFalse(self.bob.http.get(f"/lobby/{room}").get_json()["closed"])

    def test_the_door_survives_a_restart(self):
        self.sees(self.dan, self.room)
        self.ann.emit("remove_watcher", lobby_id=self.room, player_id=self.dan.id)
        private = started_game(self.ann, self.bob, private=True)
        self.ann.emit("set_door", lobby_id=private, closed=False)
        with app.app_context():
            for room in (self.room, private):
                server_state.active_games.pop(room), server_state.lobbies.pop(room)
            games.restore_games()
        self.assertFalse(self.sees(self.dan, self.room))
        self.assertTrue(self.sees(Client("Eve"), self.room) and self.sees(self.dan, private))

    def test_a_player_can_play_for_an_absent_one(self):
        room = self.room
        me = {self.ann.id: self.ann, self.bob.id: self.bob}
        absent = current(room)["id"]
        other = self.bob if absent == self.ann.id else self.ann
        # while they are here: no
        other.emit("pass_turn", lobby_id=room, as_player=absent)
        self.assertIn("is here", other.received("game_error")[0]["msg"])
        me[absent].emit("leave_game", lobby_id=room)
        self.assertEqual(other.received("presence")[-1]["online"], [other.id])
        other.emit("pass_turn", lobby_id=room, as_player=absent)
        self.assertEqual(other.received("game_error"), [])
        self.assertNotEqual(state(room)["phase"], "actions")
        with app.app_context():
            event = store.db.session.get(store.GameRecordModel, room).events.all()[-1]
            self.assertEqual((event.event, event.player_id, event.data["covered_by"]),
                             ("pass_turn", absent, other.id))

    def test_someone_new_can_take_an_offered_seat(self):
        ann, bob, dan, room = self.ann, self.bob, self.dan, self.room
        dan.emit("join_game", lobby_id=room)
        dan.emit("take_seat", lobby_id=room, player_id=bob.id)        # not offered
        self.assertIn("isn't free", dan.received("game_error")[0]["msg"])
        ann.emit("open_seat", lobby_id=room, player_id=bob.id)        # Bob is here
        self.assertIn("is here", ann.received("game_error")[0]["msg"])
        bob.io.disconnect()
        ann.emit("open_seat", lobby_id=room, player_id=bob.id)
        self.assertEqual(dan.received("presence")[-1]["open_seats"], [bob.id])
        dan.emit("take_seat", lobby_id=room, player_id=bob.id)
        self.assertEqual(dan.received("game_error"), [])
        ids = [p["id"] for p in state(room)["players"]]
        self.assertIn(dan.id, ids)
        self.assertNotIn(bob.id, ids)
        self.assertIn(f"{dan.name} takes over {bob.name}'s seat", state(room)["log"][0])
        with app.app_context():
            self.assertTrue(store.is_member(room, dan.id))
            for table in (server_state.active_games, server_state.lobbies):
                table.pop(room)
            games.restore_games()                       # a restart: the seat is still Dan's
        self.assertIn(dan.id, server_state.lobbies[room].members)
        self.assertNotIn(bob.id, server_state.lobbies[room].members)
        # Dan plays on, and the recorded game still replays exactly
        if current(room)["id"] == dan.id:
            dan.emit("pass_turn", lobby_id=room)
        else:
            ann.emit("pass_turn", lobby_id=room)
        self.assertNotEqual(state(room)["phase"], "actions")
        with app.app_context():
            _, problems = verify_record(store.db.session.get(store.GameRecordModel, room))
        self.assertEqual(problems, [])

    def test_rematch_opens_one_room_for_everyone(self):
        ann, bob, room = self.ann, self.bob, self.room
        ann.emit("rematch", lobby_id=room)
        self.assertIn("isn't over", ann.received("game_error")[0]["msg"])
        state(room)["status"] = "lost"
        ann.emit("rematch", lobby_id=room)
        new = ann.received("rematch_room")[0]["room"]
        self.assertEqual(bob.received("presence")[-1]["rematch"], new)
        bob.emit("rematch", lobby_id=room)
        self.assertEqual(bob.received("rematch_room")[0]["room"], new)
        lobby = server_state.lobbies[new]
        self.assertEqual((lobby.name, lobby.difficulty, lobby.creator_id), ("Table", 4, ann.id))
        self.assertFalse(lobby.tutorial)

    def test_a_bad_command_leaves_the_game_as_it_was(self):
        import copy
        from unittest import mock
        from lib import game_actions
        room = self.room
        player = next(c for c in (self.ann, self.bob) if c.id == current(room)["id"])
        before = copy.deepcopy(state(room))
        player.emit("move_player", lobby_id=room, city=["not", "a", "city"])
        self.assertIn("expected text", player.received("game_error")[0]["msg"])

        def half_done(self, s, p):              # a rules bug halfway through a move
            s["outbreaks"] = 7
            raise KeyError("oops")
        with mock.patch.object(game_actions.TreatDisease, "play", half_done), \
                mock.patch.dict(os.environ, {"CRASH_LOUDLY": ""}):
            player.emit("treat_disease", lobby_id=room)
        self.assertIn("Something went wrong", player.received("game_error")[0]["msg"])
        self.assertEqual(state(room), before)                       # nothing changed
        with app.app_context():
            record = store.db.session.get(store.GameRecordModel, room)
            self.assertEqual(record.last_seq, 0)                    # and nothing recorded

    def test_unlimited_undo_rooms(self):
        """The option reaches the list, the room, the game and a rematch; the
        other player takes back a whole turn, also after a restart."""
        import copy
        ann, bob = self.ann, self.bob
        ann.emit("create_lobby", name="Back", difficulty=4, max_player=2, unlimited_undo=True)
        room = ann.received("lobby_created")[0]["id"]
        self.assertTrue(next(lob for lob in bob.http.get("/lobbies").get_json() if lob["lobby_id"] == room)["unlimited_undo"])
        ann.emit("join_lobby", lobby_id=room)
        self.assertTrue(ann.received("room_state")[-1]["unlimited_undo"])
        bob.emit("join_lobby", lobby_id=room)
        bob.emit("set_ready", lobby_id=room, ready=True)
        ann.emit("start_game", lobby_id=room)
        for c in (ann, bob):
            c.emit("join_game", lobby_id=room)
            c.io.get_received()
        start = copy.deepcopy(state(room))
        first, other = (ann, bob) if current(room)["id"] == ann.id else (bob, ann)
        moves = 0
        first.emit("pass_turn", lobby_id=room)
        while state(room)["turn_number"] == 1 and moves < 20:
            moves += 1
            s = state(room)
            if s["phase"] == "discard":
                who = ann if s["pending_discard"] == ann.id else bob
                who.emit("discard_card", lobby_id=room, card=next(p for p in s["players"] if p["id"] == who.id)["hand"][0]["name"])
            elif s["phase"] == "epidemic_pause":
                first.emit("continue_drawing", lobby_id=room)
            else:
                first.emit("infect_cities", lobby_id=room)
        self.assertEqual(state(room)["turn_number"], 2)
        with app.app_context():
            for table in (server_state.active_games, server_state.lobbies):
                table.pop(room)
            games.restore_games()
        self.dan.emit("undo", lobby_id=room)                        # not a player
        self.assertEqual(state(room)["turn_number"], 2)
        for _ in range(moves + 1):
            other.emit("undo", lobby_id=room)
        self.assertEqual({**state(room), "log": 0}, {**start, "log": 0})
        self.assertEqual(other.received("game_error"), [])
        other.emit("undo", lobby_id=room)
        self.assertIn("nothing to undo", other.received("game_error")[0]["msg"])
        with app.app_context():
            self.assertEqual(verify_record(store.db.session.get(store.GameRecordModel, room))[1], [])
        state(room)["status"] = "lost"
        ann.emit("rematch", lobby_id=room)
        self.assertTrue(server_state.lobbies[ann.received("rematch_room")[0]["room"]].unlimited_undo)

    def test_an_undone_forecast_is_one_move_everywhere(self):
        ann, bob = self.ann, self.bob
        ann.emit("create_lobby", name="Seer", difficulty=4, max_player=2, unlimited_undo=True)
        room = ann.received("lobby_created")[0]["id"]
        for c in (ann, bob):
            c.emit("join_lobby", lobby_id=room)
        bob.emit("set_ready", lobby_id=room, ready=True)
        from unittest import mock
        with mock.patch("games.random.randrange", return_value=33):         # deals Forecast to someone
            ann.emit("start_game", lobby_id=room)
        for c in (ann, bob):
            c.emit("join_game", lobby_id=room)
            c.io.get_received()
        holder = next(p["id"] for p in state(room)["players"] if any(c["name"] == "Forecast" for c in p["hand"]))
        seer = ann if holder == ann.id else bob
        for _ in range(2):
            seer.emit("play_event", lobby_id=room, card="Forecast")
            seer.emit("forecast_peek", lobby_id=room)
            names = [c["name"] for c in seer.received("forecast_cards")[0]["cards"]]
            seer.emit("arrange_forecast", lobby_id=room, order=names[::-1])
            self.assertNotIn("pending_forecast", state(room))
            with app.app_context():                             # (a restart in between)
                for table in (server_state.active_games, server_state.lobbies):
                    table.pop(room)
                games.restore_games()
            bob.emit("undo", lobby_id=room)
            hand = next(p["hand"] for p in state(room)["players"] if p["id"] == holder)
            self.assertIn("Forecast", [c["name"] for c in hand])
            self.assertEqual([c["name"] for c in state(room)["infection_cards"][:6]], names)
        replay = ann.http.get(f"/replay/{room}").get_json()
        self.assertEqual((replay["undone"], replay["steps"]), (2, []))
        # played again, and kept: the replay tells nobody the order while the game goes on
        seer.emit("play_event", lobby_id=room, card="Forecast")
        seer.emit("arrange_forecast", lobby_id=room, order=names[::-1])
        for c in (ann, bob):
            steps = c.http.get(f"/replay/{room}").get_json()["steps"]
            self.assertEqual([(s["event"], s["data"]) for s in steps],
                             [("play_event", {"card": "Forecast"}), ("arrange_forecast", {})])
        with app.app_context():
            record = store.db.session.get(store.GameRecordModel, room)
            record.status = "lost"                              # (over, not saved: nothing left to spoil)
            with app.test_request_context():
                steps = replays.replay_response(record).get_json()["steps"]
            self.assertEqual(steps[-1]["data"], {"order": names[::-1]})
        with app.app_context():
            self.assertEqual(verify_record(store.db.session.get(store.GameRecordModel, room))[1], [])

    def test_tutorial_rooms(self):
        """The tutorial option reaches the lobby list, the room, the game and a rematch."""
        ann, bob = self.ann, self.bob
        ann.emit("create_lobby", name="Learn", difficulty=4, max_player=2, tutorial=True)
        room = ann.received("lobby_created")[0]["id"]
        listed = next(lob for lob in bob.http.get("/lobbies").get_json() if lob["lobby_id"] == room)
        self.assertTrue(listed["tutorial"])
        ann.emit("join_lobby", lobby_id=room)
        self.assertTrue(ann.received("room_state")[-1]["tutorial"])
        bob.emit("join_lobby", lobby_id=room)
        bob.emit("set_ready", lobby_id=room, ready=True)
        ann.emit("start_game", lobby_id=room)
        ann.emit("join_game", lobby_id=room)
        self.assertTrue(ann.received("game_update")[-1]["tutorial"])
        state(room)["status"] = "lost"
        ann.emit("rematch", lobby_id=room)
        self.assertTrue(server_state.lobbies[ann.received("rematch_room")[0]["room"]].tutorial)


if __name__ == "__main__":
    unittest.main()
