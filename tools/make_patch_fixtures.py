"""Write test cases for the browser's patch code (front/src/lib/patch.js):
pairs of documents and the patch lib/event_store.make_diff makes between
them, so the frontend tests can check that applying it in JavaScript gives
exactly the same result as in Python.

    python -m tools.make_patch_fixtures ../front/src/lib/__fixtures__/patches.json
"""
import copy
import json
import os
import random
import sys

BACK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACK_DIR)

from lib import game_logic as g                        # noqa: E402
from lib.event_store import make_diff, apply_patch       # noqa: E402
from tests.test_event_store import random_command, cities  # noqa: E402


def synthetic():
    return [
        ("set a key", {"a": 1}, {"a": 2}),
        ("add and delete keys", {"a": 1, "b": 2}, {"b": 2, "c": [1]}),
        ("nested", {"x": {"y": {"z": 1}}}, {"x": {"y": {"z": 2, "w": None}}}),
        ("list insert", {"l": [1, 2, 3]}, {"l": [1, 9, 2, 3]}),
        ("list delete", {"l": [1, 2, 3, 4]}, {"l": [1, 4]}),
        ("list replace same size", {"l": [{"n": 1}, {"n": 2}]}, {"l": [{"n": 1}, {"n": 3}]}),
        ("list reorder", {"l": ["a", "b", "c", "d"]}, {"l": ["d", "c", "b", "a"]}),
        ("list emptied", {"l": [1, 2]}, {"l": []}),
        ("type change", {"v": [1]}, {"v": {"one": 1}}),
        ("whole document", [1, 2], {"now": "a dict"}),
        ("unicode", {"s": "Atlanta -> Chicago"}, {"s": "↶ Ann undid: Atlanta → Chicago"}),
    ]


def game_steps(seed=5, steps=12):
    """Consecutive public views of a random game, as the server sends them."""
    rng = random.Random(seed)
    players = [{"id": f"p{i}", "name": f"P{i}", "role": None} for i in range(3)]
    state = g.new_game_state(cities(), players, 5, seed=seed)
    out = []
    from lib.game_actions import run_action
    while len(out) < steps and state["status"] == "playing":
        before = g.public_view(copy.deepcopy(state))
        event, pid, data = random_command(state, rng)
        try:
            run_action(state, event, pid, data)
        except g.IllegalMove:
            continue
        out.append((f"game step: {event}", before, g.public_view(copy.deepcopy(state))))
    return out


def main(path):
    cases = []
    for name, old, new in synthetic():
        ops = make_diff(old, new)
        assert apply_patch(old, ops) == new, name
        cases.append({"name": name, "old": old, "new": new, "ops": ops})
    # one game: its first public view, the patches of the next steps, the last view
    steps = game_steps(steps=40)
    start, end = steps[0][1], steps[-1][2]
    sequence = [{"event": name, "ops": make_diff(old, new)} for name, old, new in steps]
    check = start
    for step in sequence:
        check = apply_patch(check, step["ops"])
    assert check == end
    fixtures = {"cases": cases, "game": {"start": start, "steps": sequence, "end": end}}
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(fixtures, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(cases)} cases + a game of {len(sequence)} steps -> {path} ({os.path.getsize(path) // 1024} KB)")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "patch_fixtures.json")
