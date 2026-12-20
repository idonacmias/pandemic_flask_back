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
from tests.database import test_database, POSTGRES, log_in_as_guest   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("stats", _tmp.name)
os.environ["MAIL_MODE"] = "test"           # never real email from the tests (lib/mailer.py)
from app import app, socketio            # noqa: E402  (after DATABASE_URL)
import db as store                        # noqa: E402
import server_state                       # noqa: E402
from lib.game_stats import compute_stats  # noqa: E402
os.environ.pop("DATABASE_URL", None)

COLORS = ("Blue", "Yellow", "Black", "Red")


class Client:
    def __init__(self, name):
        self.http = app.test_client()
        self.name = log_in_as_guest(self.http, name)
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
        self.assertEqual({p["name"] for p in stats["players"]}, {self.ann.name, self.bob.name})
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
            store.StatsMemberModel.query.filter_by(game_id=self.room).delete()     # (its players first)
            store.db.session.delete(store.db.session.get(store.GameStatsModel, self.room))
            store.db.session.commit()
            self.assertEqual(store.backfill_game_stats(), 1)
            self.assertEqual(store.backfill_game_stats(), 0)
            store.StatsMemberModel.query.filter_by(game_id=self.room).delete()     # (its players first)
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
        self.assertEqual(stats["score"], (100 + 70 + 150 + 50) * 1.5)        # Standard: x1.5
        self.assertEqual(len(stats["score_parts"]), 4)
        self.assertEqual(stats["score_factor"], {"label": "Standard difficulty", "factor": 1.5})

    def test_a_dispatcher_request_counts_only_if_agreed_to(self):
        s0 = _state(pending_request=None)
        s0["players"] = [{"id": "a", "name": "Ann", "role": "Dispatcher", "city": "Atlanta"},
                         {"id": "b", "name": "Bob", "role": "Medic", "city": "Atlanta"}]
        asked = copy.deepcopy(s0)
        asked["pending_request"] = {"from_id": "a", "pawn_id": "b", "city": "Chicago"}
        moved = copy.deepcopy(s0)
        moved["players"][1]["city"] = "Chicago"
        ev = lambda seq, event, pid: SimpleNamespace(   # noqa: E731
            seq=seq, event=event, player_id=pid, data=None, created_at=None)
        for answer, count in ((s0, 0), (moved, 1)):
            ann, bob = compute_stats({"difficulty": 4}, [
                (ev(0, "start_game", None), s0), (ev(1, "move_player", "a"), asked),
                (ev(2, "answer_request", "b"), answer)])["players"]
            self.assertEqual((ann["actions"], ann["moves"], bob["actions"], bob["moves"]), (count, count, 0, 0))

    def test_older_scores_are_worked_out_again(self):
        from lib.game_stats import rescore, SCORE_VERSION
        old = {"status": "won", "difficulty": 6, "player_cards_left": 3, "outbreaks": 8, "eradicated": [],
               "score": 630, "score_parts": [{"label": "epidemic cards", "points": 600}]}
        new = rescore(dict(old))
        self.assertEqual((new["score"], new["score_version"]), (130 * 2, SCORE_VERSION))
        self.assertIsNone(rescore({"status": "lost", "outbreaks": 8})["score"])


class HighScoreAndProfileTests(unittest.TestCase):
    """/highscores, /player/<id>, and who may watch a replay. One real game
    (lost), and won ones made from copies of its records with a score."""

    @classmethod
    def setUpClass(cls):
        cls.ann, cls.bob, cls.dan = Client("Ann"), Client("Bob"), Client("Dan")
        cls.room = cls.ann.new_room("Real", 5)
        for c in (cls.ann, cls.bob):
            c.emit("join_lobby", lobby_id=cls.room)
        cls.bob.emit("set_ready", lobby_id=cls.room, ready=True)
        cls.ann.emit("start_game", lobby_id=cls.room)
        play_until_the_end([cls.ann, cls.bob], cls.room)
        # won copies: (id, score, difficulty, private)
        with app.app_context():
            real = store.db.session.get(store.GameRecordModel, cls.room)
            real_stats = store.db.session.get(store.GameStatsModel, cls.room)
            for gid, score, difficulty, private in (("won-a", 700, 5, False), ("won-b", 900, 6, False),
                                                    ("won-c", 800, 6, True)):
                lobby = {**real.lobby, "private": private, "difficulty": difficulty}
                store.db.session.add(store.GameRecordModel(lobby_id=gid, name=f"Room {gid}", lobby=lobby, status="won"))
                store.db.session.add(store.GameMemberModel(game_id=gid, player_id=cls.ann.id))
                stats = {**copy.deepcopy(real_stats.stats), "status": "won", "score": score, "difficulty": difficulty}
                stats["score_version"] = 2        # as if scored so (the backfill leaves it)
                store.db.session.add(store.GameStatsModel(
                    lobby_id=gid, name=f"Room {gid}", private=private,
                    status="won", score=score, difficulty=difficulty, player_count=2,
                    turns=real_stats.turns, outbreaks=real_stats.outbreaks,
                    multi_role=False, unlimited_undo=False, tutorial=False,
                    finished_at=real_stats.finished_at, stats=stats))
                store.db.session.flush()
                store.db.session.add(store.StatsMemberModel(game_id=gid, player_id=cls.ann.id))
            store.db.session.commit()

    def test_high_scores_best_first_with_filters(self):
        games = self.dan.http.get("/highscores").get_json()["games"]
        self.assertEqual([(g["rank"], g["score"]) for g in games], [(1, 900), (2, 800), (3, 700)])
        self.assertEqual({p["name"] for p in games[0]["team"]}, {self.ann.name, self.bob.name})
        self.assertTrue(all(p["id"] for p in games[0]["team"]))
        private = games[1]
        self.assertEqual((private["private"], private["name"], private["replay"]), (True, None, False))
        self.assertIsNone(private["lobby_id"])                     # (whoever has it could try the game's door)
        self.assertEqual(self.dan.http.get("/game/won-c/stats").status_code, 404)
        self.assertEqual(self.ann.http.get("/game/won-c/stats").status_code, 200)
        profile = self.dan.http.get(f"/player/{self.ann.id}").get_json()
        self.assertNotIn("won-c", str(profile))
        self.assertEqual(games[0]["replay"], True)                 # over and public: anyone may watch
        mine = self.ann.http.get("/highscores").get_json()["games"][1]
        self.assertEqual((mine["name"], mine["replay"]), ("Room won-c", True))   # her own private room
        only5 = self.dan.http.get("/highscores?difficulty=5").get_json()["games"]
        self.assertEqual([g["lobby_id"] for g in only5], ["won-a"])
        for count in (1, 3, 4):                                    # a list for every team size
            self.assertEqual(self.dan.http.get(f"/highscores?players={count}").get_json()["games"], [])
        self.assertEqual(len(self.dan.http.get("/highscores?players=2").get_json()["games"]), 3)
        self.assertEqual(len(self.dan.http.get("/highscores?limit=1").get_json()["games"]), 1)
        self.assertEqual(app.test_client().get("/highscores").status_code, 401)

    def test_brackets_never_mix(self):
        def scores(query, bracket):
            games = self.dan.http.get(f"/highscores?bracket={bracket}&{query}").get_json()["games"]
            self.assertEqual([g["rank"] for g in games], list(range(1, len(games) + 1)))     # ranked in its own list
            return [g["score"] for g in games]
        with app.app_context():
            rows = {gid: store.db.session.get(store.GameStatsModel, gid) for gid in ("won-a", "won-b", "won-c")}
            rows["won-a"].multi_role = True
            rows["won-b"].multi_role = rows["won-b"].unlimited_undo = True       # both: still an undo game
            store.db.session.commit()
        try:
            self.assertEqual(scores("", "classic"), [800])
            self.assertEqual(scores("", "multi_role"), [700])
            self.assertEqual(scores("", "unlimited_undo"), [900])
            self.assertEqual(scores("difficulty=5", "unlimited_undo"), [])
            self.assertEqual(self.dan.http.get("/highscores?bracket=all").status_code, 404)
            me = self.ann.http.get("/player/me").get_json()
            self.assertEqual(me["best"], {"score": 800, "lobby_id": "won-c"})          # not the undo game
            self.assertEqual(me["won"], 3)
        finally:
            with app.app_context():
                for gid in ("won-a", "won-b"):
                    row = store.db.session.get(store.GameStatsModel, gid)
                    row.multi_role = row.unlimited_undo = False
                store.db.session.commit()

    def test_settings_saved_and_backfilled(self):
        with app.app_context():
            row = lambda: store.db.session.get(store.GameStatsModel, self.room)   # noqa: E731
            record = store.db.session.get(store.GameRecordModel, self.room)
            self.assertEqual((row().multi_role, row().unlimited_undo, row().tutorial), (False, False, False))
            lobby = record.lobby
            record.lobby = {**lobby, "unlimited_undo": True}
            row().multi_role = row().unlimited_undo = row().tutorial = None        # saved before the columns
            store.db.session.commit()
            store.backfill_game_stats()
            self.assertEqual((row().multi_role, row().unlimited_undo, row().tutorial), (False, True, False))
            record.lobby, row().unlimited_undo = lobby, False
            # its record is gone: the team tells if a role was there twice
            team = [{"id": "x", "name": "X", "role": "Medic"}, {"id": "y", "name": "Y", "role": "Medic"}]
            store.db.session.add(store.GameStatsModel(
                lobby_id="gone", status="lost", stats={"status": "lost", "outbreaks": 8, "players": team}))
            store.db.session.commit()
            store.backfill_game_stats()
            gone = store.db.session.get(store.GameStatsModel, "gone")
            self.assertEqual((gone.multi_role, gone.unlimited_undo), (True, False))
            store.db.session.delete(gone)
            store.db.session.commit()

    def test_profile(self):
        me = self.ann.http.get("/player/me").get_json()
        self.assertEqual((me["id"], me["name"], me["account"]), (self.ann.id, "Ann", False))
        self.assertEqual((me["played"], me["won"], me["lost"], me["playing"]), (4, 3, 1, 0))
        self.assertEqual(me["best"], {"score": 900, "lobby_id": "won-b"})
        self.assertEqual(sum(n for _, n in me["roles"]), 4)
        self.assertEqual(me["by_difficulty"]["6"], {"played": 2, "won": 2})
        self.assertGreater(me["totals"]["moves"], 0)
        self.assertEqual(len(me["games"]), 4)
        self.assertTrue(all(g["role"] for g in me["games"]))
        bob = self.dan.http.get(f"/player/{self.bob.id}").get_json()
        self.assertEqual((bob["played"], bob["won"]), (1, 0))      # the copies count only Ann as a member
        self.assertEqual(self.dan.http.get("/player/nobody").status_code, 404)
        self.assertEqual(app.test_client().get("/player/me").status_code, 401)

    def test_who_may_watch_a_replay(self):
        r = self.dan.http.get(f"/replay/{self.room}")              # not his game, but over and public
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.get_json()["shared"], r.get_json()["share_token"], r.get_json()["lobby_id"]),
                         (True, None, None))
        self.assertEqual(self.ann.http.get(f"/replay/{self.room}").get_json()["shared"], False)
        self.assertEqual(self.dan.http.get("/replay/won-c").status_code, 404)   # a private room
        carl, eve = Client("Carl"), Client("Eve")
        room = carl.new_room("Going", 4)
        for c in (carl, eve):
            c.emit("join_lobby", lobby_id=room)
        eve.emit("set_ready", lobby_id=room, ready=True)
        carl.emit("start_game", lobby_id=room)
        self.assertEqual(self.dan.http.get(f"/replay/{room}").status_code, 404)  # still being played
        self.assertEqual(carl.http.get(f"/replay/{room}").status_code, 200)

    def test_backfill_adds_the_players_ids(self):
        with app.app_context():
            row = store.db.session.get(store.GameStatsModel, self.room)
            stats = copy.deepcopy(row.stats)
            for seat in stats["players"]:
                del seat["id"]
            row.stats = stats
            store.db.session.commit()
            self.assertGreaterEqual(store.backfill_game_stats(), 1)
            ids = {seat["id"] for seat in store.db.session.get(store.GameStatsModel, self.room).stats["players"]}
        self.assertEqual(ids, {self.ann.id, self.bob.id})


if __name__ == "__main__":
    unittest.main()
