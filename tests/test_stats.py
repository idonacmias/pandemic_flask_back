"""Statistics of finished games (lib/game_stats.py, db.game_stats): worked
out from the recorded history, saved when a game ends, backfilled for older
games, served at /game/<id>/stats and with the replay.
Run from back/:  python -m unittest discover tests"""
import copy
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.name}/stats.db"
from app import app, socketio            # noqa: E402  (after DATABASE_URL)
import db as store                        # noqa: E402
import server_state                       # noqa: E402
from lib.game_stats import compute_stats  # noqa: E402
os.environ.pop("DATABASE_URL", None)

COLORS = ("Blue", "Yellow", "Black", "Red")


class Client:
    def __init__(self, name):
        self.http = app.test_client()
        self.http.post("/login", json={"name": name})
        self.io = socketio.test_client(app, flask_test_client=self.http)
        self.id = self.http.get("/me").get_json()["id"]

    def emit(self, event, **data):
        self.io.emit(event, data)

    def new_room(self, name, difficulty):
        self.emit("create_lobby", name=name, difficulty=difficulty, max_player=2)
        return next(m["args"][0]["id"] for m in self.io.get_received() if m["name"] == "lobby_created")


def play_until_the_end(clients, room, max_steps=2000):
    """Every turn: drive somewhere, end the actions, discard when asked,
    infect. Without curing anything the game is lost sooner or later."""
    by_id = {c.id: c for c in clients}
    s = lambda: server_state.active_games[room]["game_state"]   # noqa: E731
    for _ in range(max_steps):
        st = s()
        if st["status"] != "playing":
            return st
        cur = st["players"][st["current_player"]]
        if st["phase"] == "discard":
            p = next(p for p in st["players"] if p["id"] == st["pending_discard"])
            by_id[p["id"]].emit("discard_card", lobby_id=room, card=p["hand"][0]["name"])
        elif st["phase"] == "epidemic_pause":
            by_id[cur["id"]].emit("continue_drawing", lobby_id=room)
        elif st["phase"] == "infect":
            by_id[cur["id"]].emit("infect_cities", lobby_id=room)
        elif st["actions_left"] == 4:
            by_id[cur["id"]].emit("move_player", lobby_id=room, city=st["cities"][cur["city"]]["routes"][0])
        else:
            by_id[cur["id"]].emit("pass_turn", lobby_id=room)
    raise AssertionError("the game did not end")


class PlayedGameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ann, cls.bob = Client("Ann"), Client("Bob")
        cls.room = cls.ann.new_room("Stats", 6)
        for c in (cls.ann, cls.bob):
            c.emit("join_lobby", lobby_id=cls.room)
        cls.bob.emit("set_ready", lobby_id=cls.room, ready=True)
        cls.ann.emit("start_game", lobby_id=cls.room)
        cls.final = play_until_the_end([cls.ann, cls.bob], cls.room)

    def test_saved_when_the_game_ends(self):
        with app.app_context():
            row = store.db.session.get(store.GameStatsModel, self.room)
            self.assertIsNotNone(row)
            stats = row.stats
        self.assertEqual(stats["status"], "lost")
        self.assertIsNone(stats["score"])
        self.assertEqual((row.status, row.difficulty, row.player_count, row.turns, row.outbreaks),
                         ("lost", 6, 2, self.final["turn_number"], self.final["outbreaks"]))
        self.assertEqual(stats["result"], self.final["result"])
        self.assertEqual(sum(stats["outbreaks_by_turn"]), self.final["outbreaks"])
        self.assertEqual(len(stats["outbreaks_by_turn"]), self.final["turn_number"])
        self.assertEqual(len(stats["epidemics"]), self.final["epidemics_drawn"])
        self.assertEqual({p["name"] for p in stats["players"]}, {"Ann", "Bob"})
        moves = sum(p["moves"] for p in stats["players"])
        self.assertGreater(moves, 0)
        self.assertEqual(sum(p["actions"] for p in stats["players"]), moves)   # they only moved
        cubes_on_board = sum(24 - self.final["cubes_left"][c] for c in COLORS)
        removed = sum(p["cubes_removed"] for p in stats["players"])
        setup_cubes = 3 * 3 + 3 * 2 + 3 * 1         # placed before the first event: not counted
        self.assertEqual(setup_cubes + stats["cubes_placed"] - removed, cubes_on_board)
        for c in COLORS:
            self.assertLessEqual(stats["fewest_cubes_left"][c], self.final["cubes_left"][c])
        self.assertIsNotNone(stats["duration_seconds"])

    def test_served_to_logged_in_players_and_with_the_replay(self):
        r = self.bob.http.get(f"/game/{self.room}/stats")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["turns"], self.final["turn_number"])
        watcher = Client("Dan")                       # saw it end: may see the numbers
        self.assertEqual(watcher.http.get(f"/game/{self.room}/stats").status_code, 200)
        self.assertEqual(app.test_client().get(f"/game/{self.room}/stats").status_code, 401)
        self.assertEqual(self.ann.http.get(f"/replay/{self.room}").get_json()["stats"]["turns"],
                         self.final["turn_number"])

    def test_backfill_and_on_demand_for_games_without_stats(self):
        with app.app_context():
            store.db.session.delete(store.db.session.get(store.GameStatsModel, self.room))
            store.db.session.commit()
            self.assertEqual(store.backfill_game_stats(), 1)
            self.assertEqual(store.backfill_game_stats(), 0)
            store.db.session.delete(store.db.session.get(store.GameStatsModel, self.room))
            store.db.session.commit()
        self.assertEqual(self.ann.http.get(f"/game/{self.room}/stats").status_code, 200)   # made then
        with app.app_context():
            self.assertIsNotNone(store.game_stats(self.room))

    def test_none_for_a_game_in_progress(self):
        carl, eve = Client("Carl"), Client("Eve")
        room = carl.new_room("Going", 4)
        for c in (carl, eve):
            c.emit("join_lobby", lobby_id=room)
        eve.emit("set_ready", lobby_id=room, ready=True)
        carl.emit("start_game", lobby_id=room)
        self.assertEqual(carl.http.get(f"/game/{room}/stats").status_code, 404)


def _state(**over):
    s = {"players": [{"id": "a", "name": "Ann", "role": "Medic"}, {"id": "b", "name": "Bob", "role": "Scientist"}],
         "turn_number": 1, "outbreaks": 0, "log": [], "status": "playing", "result": None,
         "cures": {c: "none" for c in COLORS}, "cubes_left": {c: 24 for c in COLORS}, "player_cards": [1] * 20}
    s.update(over)
    return s


class ComputeTests(unittest.TestCase):
    def test_a_won_game_scores_and_credits_the_cures(self):
        t0 = datetime(2026, 1, 1, 12, 0)
        ev = lambda seq, event, pid=None, data=None: SimpleNamespace(   # noqa: E731
            seq=seq, event=event, player_id=pid, data=data, created_at=t0 + timedelta(minutes=seq))
        s0 = _state(cubes_left={"Blue": 20, "Yellow": 22, "Black": 24, "Red": 21})
        s1 = copy.deepcopy(s0)                       # Ann treats 2 blue
        s1["cubes_left"]["Blue"] = 22
        s1["log"] = ["Ann treats 2 Blue cube(s) in Paris"]
        s2 = copy.deepcopy(s1)                       # an undone move (left out)
        s2["log"] = ["Bob: Paris -> London (driving)"] + s2["log"]
        s3 = copy.deepcopy(s1)
        s3["log"] = ["↶ Bob undid: Bob: Paris -> London (driving)"] + s1["log"]
        s4 = copy.deepcopy(s3)                       # turn 1 ends: an epidemic and 2 outbreaks
        s4.update(turn_number=2, outbreaks=2)
        s4["cubes_left"]["Red"] = 15
        s4["log"] = ["--- Bob's turn (Scientist) ---", "OUTBREAK of Red in Lagos (2/8)",
                     "EPIDEMIC in Lagos! Infection rate is now 2"] + s3["log"]
        s5 = copy.deepcopy(s4)                       # Bob cures all four and wins (blue eradicated)
        s5.update(status="won", result="All four diseases are cured!",
                  cures={"Blue": "eradicated", "Yellow": "cured", "Black": "cured", "Red": "cured"})
        s5["player_cards"] = [1] * 7
        history = [(ev(0, "start_game"), s0), (ev(1, "treat_disease", "a"), s1),
                   (ev(2, "move_player", "b"), s2), (ev(3, "undo", "b", {"undoes": 2}), s3),
                   (ev(4, "infect_cities", "a"), s4), (ev(5, "discover_cure", "b"), s5)]
        stats = compute_stats({"difficulty": 5}, history)

        self.assertEqual(stats["status"], "won")
        self.assertEqual(stats["outbreaks_by_turn"], [2, 0])
        self.assertEqual(stats["epidemics"], [{"turn": 1, "city": "Lagos"}])
        self.assertEqual([c["by"] for c in stats["cures"]], ["Bob"] * 4)
        self.assertEqual(stats["eradicated"], [{"color": "Blue", "turn": 2}])
        ann, bob = stats["players"]
        self.assertEqual((ann["cubes_removed"], ann["actions"]), (2, 1))
        self.assertEqual((bob["moves"], bob["cures"]), (0, 4))          # the undone move doesn't count
        self.assertEqual(stats["undone_moves"], 1)
        self.assertEqual(stats["fewest_cubes_left"]["Red"], 15)
        self.assertEqual(stats["duration_seconds"], 5 * 60)
        # 100 x 5 epidemic cards + 10 x 7 cards left + 25 x (8 - 2) + 50 x 1 eradicated
        self.assertEqual(stats["score"], 500 + 70 + 150 + 50)
        self.assertEqual(len(stats["score_parts"]), 4)


if __name__ == "__main__":
    unittest.main()
