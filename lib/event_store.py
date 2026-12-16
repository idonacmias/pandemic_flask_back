"""Event sourcing helpers - pure Python, no Flask, no database.

A game is stored as a list of events. Each event keeps
  * the command    : event name, player id, payload  (what was asked)
  * the changes    : a patch from the state before to the state after
  * a state hash   : checksum of the state after
  * a snapshot     : the full state (only now and then; at least for event 0)

Restoring a game applies the recorded patches, so it does not depend on the
current rules code: old games always load. check_events() replays each command
with the CURRENT rules and compares with the recorded changes - the place where
they differ is where a rule (or a bug fix) changed behaviour.

Patch format: a list of operations, applied in order
  {"op": "set",    "path": [...], "value": v}
  {"op": "del",    "path": [...]}
  {"op": "splice", "path": [...], "at": i, "del": n, "ins": [...]}   (lists)
"""
import copy
import difflib
import hashlib
import json


# ── Hashing ──────────────────────────────────────────────────────────────────

def _canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def state_hash(state):
    return hashlib.sha256(_canon(state).encode()).hexdigest()


# ── Diff ─────────────────────────────────────────────────────────────────────

def make_diff(old, new):
    """The patch that turns `old` into `new` (both JSON-like)."""
    ops = []
    _diff(old, new, [], ops)
    return json.loads(json.dumps(ops))     # detach from the live state


def _diff(old, new, path, ops):
    if type(old) is type(new) and old == new:
        return
    if isinstance(old, dict) and isinstance(new, dict):
        for key in old:
            if key not in new:
                ops.append({"op": "del", "path": path + [key]})
        for key, value in new.items():
            if key not in old:
                ops.append({"op": "set", "path": path + [key], "value": value})
            else:
                _diff(old[key], value, path + [key], ops)
    elif isinstance(old, list) and isinstance(new, list):
        _diff_list(old, new, path, ops)
    else:
        ops.append({"op": "set", "path": path, "value": new})


def _diff_list(old, new, path, ops):
    matcher = difflib.SequenceMatcher(None, [_canon(x) for x in old], [_canon(x) for x in new],
                                      autojunk=False)
    # Last change first, so the indexes of the earlier ones stay valid.
    for tag, i1, i2, j1, j2 in reversed(matcher.get_opcodes()):
        if tag == "equal":
            continue
        if tag == "replace" and i2 - i1 == j2 - j1:
            for k in range(i2 - i1):          # same size: patch item by item (smaller)
                _diff(old[i1 + k], new[j1 + k], path + [i1 + k], ops)
        else:
            ops.append({"op": "splice", "path": path, "at": i1, "del": i2 - i1, "ins": new[j1:j2]})


# ── Patch ────────────────────────────────────────────────────────────────────

def apply_patch(doc, ops):
    """Return a new document: `doc` with the patch applied (doc is not changed)."""
    doc = copy.deepcopy(doc)
    for op in ops:
        path = op["path"]
        if not path:                          # the whole document replaced
            if op["op"] != "set":
                raise ValueError(f"bad root operation {op['op']}")
            doc = copy.deepcopy(op["value"])
            continue
        if op["op"] == "splice":
            target = _get(doc, path)
            target[op["at"]:op["at"] + op["del"]] = copy.deepcopy(op["ins"])
            continue
        parent = _get(doc, path[:-1])
        if op["op"] == "set":
            parent[path[-1]] = copy.deepcopy(op["value"])
        elif op["op"] == "del":
            del parent[path[-1]]
        else:
            raise ValueError(f"unknown patch operation {op['op']}")
    return doc


def _get(doc, path):
    for key in path:
        doc = doc[key]
    return doc


# ── Readable differences ─────────────────────────────────────────────────────

def describe_differences(expected, actual, limit=12):
    """Lines like 'cities.Paris.disease.Blue: recorded 2, replayed 3'."""
    lines = []
    for op in make_diff(expected, actual)[:limit]:
        where = ".".join(str(p) for p in op["path"]) or "(whole state)"
        if op["op"] == "set":
            try:
                before = _short(_get(expected, op["path"]))
            except (KeyError, IndexError, TypeError):
                before = "(missing)"
            lines.append(f"{where}: recorded {before}, replayed {_short(op['value'])}")
        elif op["op"] == "del":
            lines.append(f"{where}: recorded {_short(_get(expected, op['path']))}, replayed (missing)")
        else:
            removed = _get(expected, op["path"])[op["at"]:op["at"] + op["del"]]
            lines.append(f"{where}[{op['at']}]: recorded {_short(removed)}, replayed {_short(op['ins'])}")
    return lines


def _short(value, width=90):
    text = json.dumps(value)
    return text if len(text) <= width else text[:width - 3] + "..."


# ── Checking a recorded game against the current rules ───────────────────────

def check_events(events, run_action, stop_at_first=False):
    """Replay a recorded game event by event.

    events:     dicts {seq, event, player_id, data, changes, state_hash, snapshot},
                ordered by seq; the first must carry a snapshot.
    run_action: fn(state, event, player_id, data) -> True after running one
                command with the current rules (raising if it is illegal), or
                False when the event is not a command (e.g. "start_game").

    Each event is checked from the RECORDED state before it, so one difference
    does not cascade into all the following events. Returns a list of problems:
    {seq, event, player_id, kind, details}; kind is one of
    mismatch | refused | crash | corrupt | snapshot | gap.
    """
    problems = []
    recorded = None
    previous_seq = None

    def problem(ev, kind, details):
        problems.append({"seq": ev["seq"], "event": ev["event"], "player_id": ev.get("player_id"),
                         "kind": kind, "details": details})

    for ev in events:
        first = previous_seq is None
        gap = not first and ev["seq"] != previous_seq + 1
        if gap:
            problem(ev, "gap", [f"events #{previous_seq + 1}..#{ev['seq'] - 1} are missing"])
        previous_seq = ev["seq"]

        if recorded is None or gap:
            if ev.get("snapshot") is None:
                if first:
                    problem(ev, "gap", ["the first event has no snapshot to start from"])
                recorded = None                 # skip until the next snapshot
                continue
            recorded = ev["snapshot"]           # (re)start from the stored state
            _check_hash(ev, recorded, problem)
            continue

        before = recorded
        after = apply_patch(before, ev.get("changes") or [])
        _check_hash(ev, after, problem)
        if ev.get("snapshot") is not None and ev["snapshot"] != after:
            problem(ev, "snapshot", ["the stored snapshot does not match the recorded changes:",
                                     *describe_differences(ev["snapshot"], after)])
            after = ev["snapshot"]

        replay = copy.deepcopy(before)
        try:
            replayed = run_action(replay, ev["event"], ev.get("player_id"), ev.get("data") or {})
        except Exception as e:                  # IllegalMove, or a crash in the rules
            kind = "refused" if type(e).__name__ == "IllegalMove" else "crash"
            problem(ev, kind, [f"{type(e).__name__}: {e}"])
            replayed = False
        if replayed:
            differences = describe_differences(after, replay)
            if differences:
                problem(ev, "mismatch", differences)

        recorded = after
        if stop_at_first and problems:
            break
    return problems


def _check_hash(ev, state, problem):
    if ev.get("state_hash") and state_hash(state) != ev["state_hash"]:
        problem(ev, "corrupt", ["the recorded state does not match its checksum"])
