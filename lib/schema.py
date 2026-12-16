"""Names of stored keys that were renamed, and how to rename them in stored
data (snapshots, patches, lobbies). Used by migration 0003 and by the import
of the first version's games.

Only top-level keys of the game state and of the lobby were renamed, so a
patch operation is renamed through the first element of its path (or, for an
operation on the whole state, its value).
"""

STATE_KEYS = {                       # game state: old name -> new name
    "infaction_cards": "infection_cards",
    "discard_infaction_cards": "discard_infection_cards",
    "infaction_rate": "infection_rate",
    "outbreacks": "outbreaks",
}
LOBBY_KEYS = {"multy_role": "multi_role"}


def reverse(mapping):
    return {new: old for old, new in mapping.items()}


def rename_keys(obj, mapping):
    """A copy of dict `obj` with its top-level keys renamed (other values shared)."""
    if not isinstance(obj, dict):
        return obj
    return {mapping.get(k, k): v for k, v in obj.items()}


def rename_patch(ops, mapping):
    """A copy of a patch (lib/event_store format) for the renamed state."""
    if not ops:
        return ops
    out = []
    for op in ops:
        op = dict(op)
        path = op.get("path") or []
        if path:
            op["path"] = [mapping.get(path[0], path[0])] + list(path[1:])
        elif op.get("op") == "set":                        # the whole state replaced
            op["value"] = rename_keys(op["value"], mapping)
        out.append(op)
    return out


def rename_game(game, state_mapping=STATE_KEYS, lobby_mapping=LOBBY_KEYS):
    """A game dict {lobby fields..., game_state} with both renamed."""
    game = rename_keys(game, lobby_mapping)
    if isinstance(game.get("game_state"), dict):
        game["game_state"] = rename_keys(game["game_state"], state_mapping)
    return game
