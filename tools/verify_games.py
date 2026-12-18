"""Check the recorded games against the CURRENT rules code.

For every stored event it takes the recorded state just before the event, runs
the recorded command again with today's rules, and compares the result with
the change that was recorded when the game was played. Where they differ is
where the rules changed (a bug fix, a new bug, or something non-deterministic).

It also re-runs each game's setup from its stored inputs, and checks every
stored change against its checksum.

Run from back/:
    python -m tools.verify_games                 # every game
    python -m tools.verify_games <lobby_id> ...  # some games
    python -m tools.verify_games --first         # stop each game at its first problem
    python -m tools.verify_games --json          # machine-readable report
Exit code 1 when any problem is found (handy in CI / a git hook).
"""
import argparse
import json
import os
import sys

from flask import Flask

BACK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACK_DIR)

from db import init_db, GameRecordModel                         # noqa: E402
from lib.event_store import check_events, describe_differences  # noqa: E402
from lib.game_actions import run_action                          # noqa: E402
from lib.game_logic import new_game_state, IllegalMove           # noqa: E402


MAP_FIELDS = ("x", "y", "color", "population", "routes")


def _map_of(snapshot):
    """The map the game was dealt on, from its setup snapshot (in the file's
    order and form), so a later change to files/*.json (a city renamed or
    moved) doesn't count as a difference: the deal itself is what is checked."""
    stored = (snapshot or {}).get("cities")
    if not stored or not all(all(k in c for k in MAP_FIELDS) for c in stored.values()):
        return None
    return {name: {**{k: c[k] for k in MAP_FIELDS}, "disease": {color: 0 for color in c["disease"]}}
            for name, c in stored.items()}


def check_setup(first_event):
    """Redo the setup from the stored inputs and compare with the stored state."""
    inputs = first_event.get("data") or {}
    if first_event["event"] != "start_game" or "seed" not in inputs:
        return []        # imported / recovered games have no setup to redo
    cities = _map_of(first_event["snapshot"])
    if cities is None:                       # (no map in the snapshot: today's file)
        path = os.path.join(BACK_DIR, "files", f"{inputs.get('cities_file', 'new_cities')}.json")
        with open(path, encoding="utf-8") as f:
            cities = json.load(f)
    try:
        state = new_game_state(cities, [dict(p) for p in inputs["players"]],
                               inputs["epidemics"], seed=inputs["seed"])
    except IllegalMove as e:
        return [{"seq": 0, "event": "start_game", "player_id": None, "kind": "refused",
                 "details": [f"IllegalMove: {e}"]}]
    differences = describe_differences(first_event["snapshot"], state)
    if not differences:
        return []
    return [{"seq": 0, "event": "start_game", "player_id": None, "kind": "mismatch",
             "details": differences}]


def verify_record(record, stop_at_first=False):
    events = [ev.to_dict() for ev in record.events]
    if not events:
        return events, [{"seq": None, "event": "-", "player_id": None, "kind": "gap",
                         "details": ["no events recorded"]}]
    problems = check_setup(events[0])
    if not (stop_at_first and problems):
        problems += check_events(events, run_action, stop_at_first=stop_at_first)
    return events, problems


def _names(record):
    lobby = record.lobby or {}
    snapshot_players = {}
    first = record.events.first()
    if first and first.snapshot:
        snapshot_players = {p["id"]: p["name"] for p in first.snapshot.get("players", [])}
    return snapshot_players or {pid: pid for pid in lobby.get("members", [])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("games", nargs="*", help="lobby ids (default: all games)")
    parser.add_argument("--first", action="store_true", help="stop each game at its first problem")
    parser.add_argument("--json", action="store_true", help="print a JSON report")
    args = parser.parse_args(argv)

    app = Flask(__name__, instance_path=os.path.join(BACK_DIR, "instance"))
    init_db(app)
    report = []
    with app.app_context():
        query = GameRecordModel.query.order_by(GameRecordModel.created_at)
        if args.games:
            query = query.filter(GameRecordModel.lobby_id.in_(args.games))
        for record in query.all():
            events, problems = verify_record(record, args.first)
            names = _names(record)
            report.append({
                "lobby_id": record.lobby_id, "name": record.name, "status": record.status,
                "events": len(events),
                "problems": [{**p, "player": names.get(p["player_id"], p["player_id"])} for p in problems],
            })

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print_report(report)
    return 1 if any(game["problems"] for game in report) else 0


def _print_report(report):
    if not report:
        print("no recorded games")
        return
    broken = 0
    for game in report:
        title = f"{game['name']} ({game['lobby_id'][:8]}, {game['status']}, {game['events']} events)"
        if not game["problems"]:
            print(f"OK      {title}")
            continue
        broken += 1
        print(f"BROKEN  {title}")
        for p in game["problems"]:
            who = f" by {p['player']}" if p.get("player") else ""
            print(f"    #{p['seq']} {p['event']}{who}: {p['kind']}")
            for line in p["details"]:
                print(f"        {line}")
    print(f"\n{len(report) - broken}/{len(report)} games replay exactly with the current rules")


if __name__ == "__main__":
    sys.exit(main())
