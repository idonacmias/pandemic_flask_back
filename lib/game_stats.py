"""The statistics of a finished game, from its recorded history.

compute_stats(lobby, history) reads the state after every event (as
db.game_history yields them) and returns a JSON-able dict: the numbers come
from the states themselves (outbreak counter, cubes left, cures), the log is
only used for names (which city an epidemic hit). Undone moves are left out,
as in the replay.

The score (won games only; None for a loss) ranks games in the high scores:
    100 for the win
  + 10 per card left in the player deck (time to spare)
  + 25 per outbreak below 8
  + 50 per eradicated disease
  then times the difficulty: x1 Introductory (4 epidemic cards), x1.5
  Standard (5), x2 Heroic (6). Rounded to a whole number.
SCORE_VERSION says which formula a saved score used: older ones are worked
out again from their statistics (rescore).
"""
from lib.undo import UNDO_MARK

COLORS = ("Blue", "Yellow", "Black", "Red")
MAX_OUTBREAKS = 8
ACTIONS = {"move_player", "build_research_station", "treat_disease", "share_knowledge",
           "discover_cure", "take_event"}


SCORE_VERSION = 2
DIFFICULTY_FACTOR = {4: 1, 5: 1.5, 6: 2}
DIFFICULTY_NAME = {4: "Introductory", 5: "Standard", 6: "Heroic"}


def score_parts(difficulty, player_cards_left, outbreaks, eradicated):
    """[(label, points)] of a won game's score before the difficulty, and the
    difficulty's (label, factor) (see the module docstring)."""
    parts = [
        ("the win", 100),
        ("cards left in the player deck", 10 * player_cards_left),
        ("outbreaks below 8", 25 * max(MAX_OUTBREAKS - outbreaks, 0)),
        ("eradicated diseases", 50 * eradicated),
    ]
    factor = (f"{DIFFICULTY_NAME.get(difficulty, '?')} difficulty", DIFFICULTY_FACTOR.get(difficulty, 1))
    return parts, factor


def rescore(stats):
    """Set the score fields of a game's statistics (with the current formula):
    score, score_parts, score_factor, score_version. Returns stats."""
    won = stats["status"] == "won"
    if won:
        parts, (label, factor) = score_parts(stats.get("difficulty"), stats.get("player_cards_left", 0),
                                             stats["outbreaks"], len(stats.get("eradicated", [])))
        stats["score"] = round(sum(points for _, points in parts) * factor)
        stats["score_parts"] = [{"label": lab, "points": points} for lab, points in parts]
        stats["score_factor"] = {"label": label, "factor": factor}
    else:
        stats.update(score=None, score_parts=[], score_factor=None)
    stats["score_version"] = SCORE_VERSION
    return stats


def _new_lines(prev, cur):
    """The log lines `cur` added after `prev`, oldest first (the log is
    newest first and capped, as in the frontend's replaySteps.newLines)."""
    log, old = cur["log"], prev["log"]
    at = log.index(old[0]) if old and old[0] in log else len(log)
    return [line for line in reversed(log[:at]) if not line.startswith(UNDO_MARK)]


def _new_epidemics(prev, cur, lines):
    """The cities of the epidemics drawn between two states, oldest first.
    How many: the game's own counter (epidemics_drawn); which: the newest
    "EPIDEMIC in" lines of the log. (Finding the new lines by the previous
    newest one can miss some when a move repeats an identical log line.)"""
    if "epidemics_drawn" in cur and "epidemics_drawn" in prev:
        count = cur["epidemics_drawn"] - prev["epidemics_drawn"]
        found = [line for line in cur["log"] if line.startswith("EPIDEMIC in ")][:max(count, 0)]
        found.reverse()
    else:                                    # (games recorded before the counter)
        found = [line for line in lines if line.startswith("EPIDEMIC in ")]
    return [line[len("EPIDEMIC in "):].split("!")[0] for line in found]


def _when(ev):
    t = getattr(ev, "created_at", None)
    return t.replace(tzinfo=None) if t is not None else None


def compute_stats(lobby, history):
    history = list(history)
    if not history:
        raise ValueError("no events")
    undone = {ev.seq for ev, _ in history if ev.event == "undo"}
    undone |= {(ev.data or {}).get("undoes") for ev, _ in history if ev.event == "undo"}
    steps = [(ev, state) for ev, state in history[1:] if ev.seq not in undone]

    first_ev, start = history[0]
    final = history[-1][1]
    seats = [{"name": p["name"], "role": p["role"], "actions": 0, "moves": 0, "cubes_removed": 0,
              "cards_shared": 0, "cures": 0, "events_played": 0, "stations_built": 0}
             for p in start["players"]]
    for seat, p in zip(seats, final["players"]):
        seat["id"] = p["id"]                     # the player's account (profiles)
        seat["name"] = p["name"]                 # whoever sits there at the end
        seat["role"] = p["role"]

    outbreaks_by_turn = {}
    epidemics, cures, eradicated = [], [], []
    min_cubes = {c: start["cubes_left"][c] for c in COLORS}
    cubes_placed = 0
    prev = start
    for ev, state in steps:
        turn = prev["turn_number"]
        seat_index = next((i for i, p in enumerate(prev["players"]) if p["id"] == ev.player_id), None)
        seat = seats[seat_index] if seat_index is not None else None
        lines = _new_lines(prev, state)

        new_outbreaks = state["outbreaks"] - prev["outbreaks"]
        if new_outbreaks > 0:
            outbreaks_by_turn[turn] = outbreaks_by_turn.get(turn, 0) + new_outbreaks
        for city in _new_epidemics(prev, state, lines):
            epidemics.append({"turn": turn, "city": city})
        for color in COLORS:
            before, after = prev["cures"].get(color), state["cures"].get(color)
            if before == "none" and after in ("cured", "eradicated"):
                cures.append({"color": color, "turn": turn, "by": seat["name"] if seat else None})
                if seat:
                    seat["cures"] += 1
            if before != "eradicated" and after == "eradicated":
                eradicated.append({"color": color, "turn": turn})
            min_cubes[color] = min(min_cubes[color], state["cubes_left"][color])
        removed = sum(max(state["cubes_left"][c] - prev["cubes_left"][c], 0) for c in COLORS)
        cubes_placed += sum(max(prev["cubes_left"][c] - state["cubes_left"][c], 0) for c in COLORS)

        if seat is not None:
            seat["cubes_removed"] += removed
            # (the Dispatcher only asked: it counts if the other player agrees)
            asked = ev.event == "move_player" and state.get("pending_request")
            if ev.event in ACTIONS and not asked:
                seat["actions"] += 1
            if ev.event == "move_player" and not asked:
                seat["moves"] += 1
            elif ev.event == "share_knowledge":
                seat["cards_shared"] += 1
            elif ev.event == "play_event":
                seat["events_played"] += 1
            elif ev.event == "build_research_station":
                seat["stations_built"] += 1
        request = prev.get("pending_request")
        if ev.event == "answer_request" and request and (
                [p["city"] for p in state["players"]] != [p["city"] for p in prev["players"]]):
            for s, p in zip(seats, prev["players"]):
                if p["id"] == request["from_id"]:
                    s["actions"] += 1
                    s["moves"] += 1
        prev = state

    started, ended = _when(first_ev), _when(history[-1][0])
    duration = int((ended - started).total_seconds()) if started and ended else None
    difficulty = (lobby or {}).get("difficulty")
    player_cards_left = len(final.get("player_cards", []))
    turns = final["turn_number"]

    return rescore({
        "status": final["status"],
        "result": final.get("result"),
        "difficulty": difficulty,
        "turns": turns,
        "duration_seconds": duration,
        "started_at": started.isoformat() if started else None,
        "ended_at": ended.isoformat() if ended else None,
        "players": seats,
        "outbreaks": final["outbreaks"],
        "outbreaks_by_turn": [outbreaks_by_turn.get(t, 0) for t in range(1, turns + 1)],
        "epidemics": epidemics,
        "cures": cures,
        "eradicated": eradicated,
        "cubes_placed": cubes_placed,
        # how close it came: the fewest cubes left of each colour, and the
        # cards left in the player deck at the end
        "fewest_cubes_left": min_cubes,
        "player_cards_left": player_cards_left,
        "undone_moves": len(undone) // 2,
    })
