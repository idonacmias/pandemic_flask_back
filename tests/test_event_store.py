"""Event sourcing tests. Run from back/:  python -m unittest discover tests"""
import copy
import functools
import json
import os
import pickle
import random
import unittest
from unittest import mock

from lib import event_store as es
from lib import game_logic as g
from lib.game_actions import run_action
from lib.game_logic import IllegalMove

CITIES_FILE = os.path.join(os.path.dirname(__file__), "..", "files", "new_cities.json")


def cities():
    with open(CITIES_FILE, encoding="utf-8") as f:
        return json.load(f)


def random_command(state, rng):
    """A random (event, player_id, data) - legal or not."""
    if state.get("pending_forecast"):
        order = [c["name"] for c in state["infection_cards"][:6]]
        rng.shuffle(order)
        return "arrange_forecast", state["pending_forecast"], {"order": order}
    if state["phase"] == g.DISCARD:
        p = next(p for p in state["players"] if p["id"] == state["pending_discard"])
        return "discard_card", p["id"], {"card": rng.choice(p["hand"])["name"]}
    cur = state["players"][state["current_player"]]
    if state.get("pending_request"):
        return "answer_request", state["pending_request"]["pawn_id"], {"accept": rng.random() < .7}
    if state["phase"] == g.EPIDEMIC_PAUSE:
        return "continue_drawing", cur["id"], {}
    if state["phase"] == g.INFECT:
        return "infect_cities", cur["id"], {}
    city = rng.choice(list(state["cities"]))
    other = rng.choice(state["players"])["id"]
    return rng.choice([
        ("move_player", cur["id"], {"city": city}),
        ("move_player", cur["id"], {"city": rng.choice(state["cities"][cur["city"]]["routes"])}),
        ("move_player", cur["id"], {"city": city, "pawn_id": other}),
        ("treat_disease", cur["id"], {}),
        ("build_research_station", cur["id"], {"remove_city": city}),
        ("discover_cure", cur["id"], {"color": rng.choice(g.COLORS)}),
        ("share_knowledge", cur["id"], {"player_id": other, "direction": rng.choice(["give", "take"])}),
        ("play_event", rng.choice(state["players"])["id"], {"card": rng.choice(list(g.EVENTS)), "city": city}),
        ("pass_turn", cur["id"], {}),
    ])


def record_random_game(seed, max_events=400):
    """Play a random game, recording it the way the server does. (Each is
    played once; every caller gets a copy of its own.)"""
    return pickle.loads(_played(seed, max_events))


@functools.lru_cache(maxsize=None)
def _played(seed, max_events):
    return pickle.dumps(_play(seed, max_events))


def _play(seed, max_events):
    rng = random.Random(seed)
    n = rng.choice([2, 3, 4])
    players = [{"id": f"p{i}", "name": f"P{i}", "role": rng.choice([None] + list(g.ROLES))} for i in range(n)]
    state = g.new_game_state(cities(), [dict(p) for p in players], rng.choice([4, 5, 6]), seed=seed)
    events = [{"seq": 0, "event": "start_game", "player_id": None, "data": {}, "changes": None,
               "state_hash": es.state_hash(state), "snapshot": copy.deepcopy(state)}]
    tries = 0
    while state["status"] == "playing" and len(events) < max_events and tries < 20000:
        tries += 1
        event, pid, data = random_command(state, rng)
        before = copy.deepcopy(state)
        try:
            run_action(state, event, pid, data)
        except IllegalMove:
            assert state == before, f"{event} changed the state and then failed"
            continue
        seq = len(events)
        events.append({"seq": seq, "event": event, "player_id": pid, "data": data,
                       "changes": es.make_diff(before, state), "state_hash": es.state_hash(state),
                       "snapshot": copy.deepcopy(state) if seq % 50 == 0 else None})
    return events, state


class DiffPatchTests(unittest.TestCase):
    def test_round_trip_examples(self):
        cases = [
            ({"a": 1, "b": [1, 2, 3]}, {"a": 2, "b": [0, 1, 3, 4], "c": None}),
            ({"log": list("abcdefghij")}, {"log": list("Xabcdefghi")}),     # insert front, drop last
            ([{"n": 1}, {"n": 2}], [{"n": 1}, {"n": 3}]),
            ({"x": {"y": {"z": 1}}}, {"x": {"y": {}}}),
            ([1, 2], {"now": "a dict"}),
            ({"a": 1}, {"a": 1.0}),                                         # type change counts
        ]
        for old, new in cases:
            patch = es.make_diff(old, new)
            self.assertEqual(es.apply_patch(old, patch), new)
            self.assertEqual(type(es.apply_patch(old, patch)), type(new))

    def test_patch_does_not_touch_input(self):
        old = {"a": [1, 2]}
        es.apply_patch(old, es.make_diff(old, {"a": [3]}))
        self.assertEqual(old, {"a": [1, 2]})

    def test_round_trip_every_event_of_random_games(self):
        sizes = []
        for seed in range(25):
            events, final = record_random_game(seed)
            state = events[0]["snapshot"]
            for ev in events[1:]:
                state = es.apply_patch(state, ev["changes"])
                self.assertEqual(es.state_hash(state), ev["state_hash"], f"seed {seed} event {ev['seq']}")
                sizes.append(len(json.dumps(ev["changes"])))
            self.assertEqual(state, final)
        full = len(json.dumps(events[0]["snapshot"]))
        print(f"\nchange size: avg {sum(sizes) // len(sizes)} B, max {max(sizes)} B "
              f"(full state {full} B)")


class DeterminismTests(unittest.TestCase):
    def test_same_seed_same_game(self):
        a, _ = record_random_game(7)
        b, _ = _play(7, 400)                     # (played again, not remembered)
        self.assertEqual([e["state_hash"] for e in a], [e["state_hash"] for e in b])

    def test_epidemic_shuffle_follows_seed(self):
        s1 = g.new_game_state(cities(), [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}], 4, seed=99)
        s2 = copy.deepcopy(s1)
        g._epidemic(s1)
        g._epidemic(s2)
        self.assertEqual(s1["infection_cards"], s2["infection_cards"])


class CheckEventsTests(unittest.TestCase):
    def test_recorded_games_replay_exactly(self):
        for seed in range(25):
            events, _ = record_random_game(seed)
            self.assertEqual(es.check_events(events, run_action), [], f"seed {seed}")

    def test_finds_a_changed_rule(self):
        events, _ = record_random_game(3)
        treats = [e["seq"] for e in events if e["event"] == "treat_disease"]
        self.assertTrue(treats)
        # "bug": treating now removes no cube at all
        with mock.patch.object(g, "_remove_cubes", lambda state, city, color, count: 0):
            problems = es.check_events(events, run_action)
        self.assertEqual(sorted({p["seq"] for p in problems if p["kind"] == "mismatch"}), treats)
        first = next(p for p in problems if p["seq"] == treats[0])
        self.assertTrue(any("disease" in line or "cubes_left" in line for line in first["details"]),
                        first["details"])

    def test_finds_a_now_illegal_command(self):
        events, _ = record_random_game(4)
        with mock.patch.object(g, "pass_turn", side_effect=IllegalMove("passing is banned")):
            problems = es.check_events(events, run_action, stop_at_first=True)
        self.assertEqual(problems[0]["kind"], "refused")
        self.assertEqual(problems[0]["event"], "pass_turn")

    def test_finds_corrupt_data(self):
        events, _ = record_random_game(5)
        events[10]["changes"] = events[10]["changes"] + [{"op": "set", "path": ["outbreaks"], "value": 7}]
        kinds = {p["kind"] for p in es.check_events(events, run_action) if p["seq"] == 10}
        self.assertIn("corrupt", kinds)

    def test_gap_resumes_from_snapshot(self):
        events = next(evs for evs, _ in map(record_random_game, range(6, 60)) if len(evs) > 60)
        del events[45]                       # event 50 has a snapshot
        problems = es.check_events(events, run_action)
        self.assertEqual([p["kind"] for p in problems], ["gap"])
        self.assertEqual(problems[0]["seq"], 46)  # and nothing after the snapshot at #50 is reported


if __name__ == "__main__":
    unittest.main()
