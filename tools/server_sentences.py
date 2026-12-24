"""Every sentence the server can show a player (log lines and messages), found
in the source, with examples filled in: front/src/lib/i18n.test.js checks that
each has its Hebrew. After adding or changing one:

    python3 tools/server_sentences.py ../front/src/lib/__fixtures__/server_sentences.json

(Only Python itself is needed.) An unknown {value} in a sentence stops it: add
an example to EXAMPLES."""
import ast
import json
import os
import sys

BACK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = ["lib/game_logic.py", "lib/undo.py", "lib/game_events.py", "lib/door.py", "lib/forms.py", "lib/capacity.py", "lib/limits.py",
         "lib/account_mail.py", "lib/google_login.py", "lobby_events.py", "server_state.py", "routes.py", "db.py"]
CALLS = {"_log": "log", "IllegalMove": "error", "AccountError": "error", "WrongPassword": "error", "TooManyTries": "error", "BadForm": "error", "GoogleError": "error",
         "_error": "error", "_chat_error": "error"}
# Only a changed page can cause these: they may stay in English.
NOT_FOR_PLAYERS = ("unknown ", "Unknown ", "direction must be", ": expected ")

PLAYER, OTHER, CITY, CARD, COLOR, ROLE = "Ann", "Bob", "Paris", "Tokyo", "Blue", "Medic"
EXAMPLES = {
    "player['name']": PLAYER, "mover['name']": PLAYER, "giver['name']": PLAYER, "player_name": PLAYER, "who": PLAYER,
    "new_name": PLAYER, "_current(state)['name']": PLAYER, "other['name']": OTHER, "pawn['name']": OTHER,
    "receiver['name']": OTHER, "old_name": OTHER, "asked['name']": OTHER, "pending['name']": OTHER,
    "_get_player(state, pending)['name']": OTHER, "ids[target]": OTHER,
    "', '.join((store.player_name(pid) for pid in waiting_for))": OTHER,
    "', '.join((store.player_name(pid) for pid in away))": OTHER,
    "player['city']": CITY, "pawn['city']": CITY, "city_name": CITY, "remove_city": CITY, "request['city']": CITY,
    "start": CITY, "card['name']": CARD, "card_name": CARD, "infection_card": CARD, "target": CARD, "target_city": CARD,
    "color": COLOR, "card['color']": COLOR, "color or 'the same color'": COLOR,
    "seat['role']": ROLE, "_current(state)['role']": ROLE,
    "cubes": 3, "removed": 2, "needed": 5, "len(cards)": 3, "state['outbreaks']": 2, "MAX_OUTBREAKS": 8,
    "state['infection_rate_value']": 3, "HAND_LIMIT": 7, "CHAT_MAX": 200, "LOBBY_NAME_MAX": 40, "NAME_MAX": 30, "PASSWORD_MIN": 8,
    "kind.replace('_', ' ')": "driving", "paid": f", discarding {CARD}", "verb": "declines",
    "UNDO_MARK": "↶ ", "entry['label']": f"{PLAYER}: {CITY} -> {CARD} (driving)",
    "role": ROLE, "name": "city", "move_type": "driving", "e": "#3",
    "reason": f"{CARD} is not adjacent to {CITY}",
    "', '.join((f\"{p['name']} is the {p['role']}\" for p in game_players))": f"{PLAYER} is the {ROLE}, {OTHER} is the Scientist",
    "'; '.join(reasons)": f"{CARD} is not adjacent to {CITY}",
}


def example(node):
    """The sentence this expression makes, or None if it isn't text."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else filled(v.value) for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and (example(node.left) or example(node.right)):
        return (example(node.left) or filled(node.left)) + (example(node.right) or filled(node.right))
    return None


def filled(node):
    source = ast.unparse(node)
    if source not in EXAMPLES:
        raise KeyError(source)
    return str(EXAMPLES[source])


def messages(tree):
    """(kind, node) of everything that looks like a sentence for the player."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.args:
            name = ast.unparse(node.func).split(".")[-1]
            if name in CALLS:
                yield CALLS[name], node.args[1 if name == "_log" else 0]
            elif name == "_lose":
                yield "lost", node.args[1]
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value in ("msg", "error"):
                    yield "error", value
        elif isinstance(node, ast.FunctionDef) and node.name in ("why_not_see",):
            for inner in ast.walk(node):
                if isinstance(inner, ast.Return) and inner.value is not None:
                    yield "error", inner.value
        elif isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) in (
                "NO_LOGIN", "FULL", "FULL_ADDRESS", "TOO_MANY_TABS", "TOO_MANY", "SORRY", "SORRY_SAVED",
                "TOO_MANY_PLAYERS", "TOO_MANY_ROOMS", "TOO_MANY_WAITING", "TOO_MANY_MOVES"):
            yield "error", node.value


def sentences():
    """{"log": [...], "error": [...]}, and what needs an example."""
    found, unknown = {"log": set(), "error": set()}, set()
    for name in FILES:
        with open(os.path.join(BACK_DIR, name), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for kind, node in messages(tree):
            for part in (node.body, node.orelse) if isinstance(node, ast.IfExp) else (node,):
                try:
                    text = example(part)
                except KeyError as e:
                    unknown.add(f"{name}:{part.lineno}  {e.args[0]}")
                    continue
                if not text or text == f"GAME LOST: {EXAMPLES['reason']}" or any(x in text for x in NOT_FOR_PLAYERS):
                    continue
                found["log" if kind == "lost" else kind].add(f"GAME LOST: {text}" if kind == "lost" else text)
    return {kind: sorted(texts) for kind, texts in found.items()}, sorted(unknown)


if __name__ == "__main__":
    result, missing = sentences()
    if missing:
        sys.exit("No example for:\n  " + "\n  ".join(missing))
    text = json.dumps(result, ensure_ascii=False, indent=1) + "\n"
    if len(sys.argv) > 1:
        with open(sys.argv[1], "w", encoding="utf-8") as f:
            f.write(text)
    else:
        print(text, end="")
