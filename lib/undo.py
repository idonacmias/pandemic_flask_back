"""Undo: take back actions. Pure Python, no Flask.

Normally only your own, as long as nothing secret was revealed (by the player
who did it, last one first):
  * the actions (move, build, treat, share, cure, store an event)
  * event cards, except Forecast (its player has seen the top of the deck)
  * discarding down to 7 during the action phase (after sharing knowledge)
Everything else ends the undo history, because it reveals cards or involves
someone else's decision: ending the actions - also by using the last one,
whatever it was - since cards are drawn then, infecting, discards after
drawing, answering a Dispatcher request, and the end of the game.

With the room's option "unlimited undo" any player may take back any command,
one by one, also other players' and past turns (drawn cards and infections go
back as they were: the decks' order is part of the state, so playing on gives
the same cards). Only a seat changing hands and the end of the game stay.

An event card is taken back as one move: the card returns to its player and
everything it did is gone. Forecast is two commands (play it, arrange the
cards), joined into one entry here.

Per game there is a stack of {seq, player_id, label, anyone, log, back}: back
is the patch from the state after the command to the one before it (not whole
states: an unlimited history would be large), log the log before it. also: the seqs of the commands joined to it.

The stack is in memory, and rebuilt from the recorded history after a restart.
An undo is stored in the event log like any command (event "undo"), so the
recorded history never loses anything.
"""
from . import game_logic as rules
from .event_store import apply_patch, make_diff

UNDO_MARK = "↶ "     # starts the "undid" log line (the replay leaves those out)

UNDOABLE = {"move_player", "build_research_station", "treat_disease", "share_knowledge",
            "discover_cure", "take_event", "play_event", "discard_card"}


def can_undo(event, data, before, after, unlimited=False):
    """May this command (that turned `before` into `after`) be taken back?"""
    if after["status"] != "playing":
        return False
    if unlimited:
        return event in rules_commands()
    if event not in UNDOABLE:
        return False
    if len(after["player_cards"]) != len(before["player_cards"]):      # the last action: cards were drawn
        return False
    if event == "play_event" and data.get("card") == rules.FORECAST:
        return False
    if event == "discard_card":     # only the hand limit during the actions, not after drawing
        return before.get("resume_phase") == rules.ACTIONS
    return True


def rules_commands():
    """Every command that plays the game (not: the setup, a seat changing hands)."""
    from .game_actions import MOVES, SEAT_EVENTS
    return MOVES.keys() - SEAT_EVENTS


def _without_log(state):
    return {k: v for k, v in state.items() if k != "log"}


def _label(player_id, before, after):
    """What the command did, from the log lines it added: the first one that
    names its player, else the first one."""
    log, old = after.get("log") or [], before.get("log") or []
    k = next(k for k in range(len(log) + 1) if log[k:] == old[:len(log) - k])
    lines = log[:k][::-1]
    name = next((p["name"] for p in before["players"] if p["id"] == player_id), None)
    return next((line for line in lines if name and name in line), lines[0] if lines else "")


def undone_seqs(events):
    """The seqs a replay or the statistics leave out: every undo and the
    commands it took back."""
    out = set()
    for ev in events:
        if ev.event == "undo":
            data = ev.data or {}
            out |= {ev.seq, data.get("undoes"), *(data.get("also") or [])}
    return out


class UndoStacks:
    def __init__(self):
        self._stacks = {}           # game id -> [entry, ...]

    def record(self, game_id, seq, event, player_id, data, before, after, unlimited=False):
        """Call after every stored command."""
        if event == "arrange_forecast" and can_undo(event, data, before, after, unlimited):
            # Nothing can come between playing Forecast and this, so the newest
            # entry is that (or there is none: a new player took the seat).
            played = self.top(game_id)
            if played:
                played["also"].append(seq)
                played["back"] = make_diff(_without_log(after), _without_log(before)) + played["back"]
        elif can_undo(event, data, before, after, unlimited):
            self._stacks.setdefault(game_id, []).append(
                {"seq": seq, "also": [], "player_id": player_id, "anyone": unlimited,
                 "label": _label(player_id, before, after) or event, "log": list(before.get("log") or []),
                 "back": make_diff(_without_log(after), _without_log(before))})
        else:
            self._stacks.pop(game_id, None)

    def top(self, game_id):
        stack = self._stacks.get(game_id)
        return stack[-1] if stack else None

    def pop(self, game_id, player_id, player_name, current):
        """(entry, the state to go back to from `current`: a new dict), or raise IllegalMove."""
        entry = self.top(game_id)
        if entry is None:
            raise rules.IllegalMove("nothing to undo - only actions since cards were last drawn can be taken back")
        if entry["player_id"] != player_id and not entry["anyone"]:
            raise rules.IllegalMove("only the player who did the last action can undo it")
        self._stacks[game_id].pop()
        state = {**apply_patch(_without_log(current), entry["back"]), "log": list(entry["log"])}
        rules._log(state, f"{UNDO_MARK}{player_name} undid: {entry['label']}")
        return entry, state

    def public(self, game_id):
        """What the players may know about the next undo."""
        entry = self.top(game_id)
        return entry and {"player_id": entry["player_id"], "label": entry["label"], "anyone": entry["anyone"]}

    def rebuild(self, game_id, history, unlimited=False):
        """After a restart: redo the stack from the game's recorded history,
        an iterable of (event row, state after it) oldest first (db.game_history)."""
        self._stacks.pop(game_id, None)
        before = None
        for ev, state in history:
            if before is not None:
                if ev.event == "undo":
                    stack = self._stacks.get(game_id)
                    if stack:
                        stack.pop()
                else:   # setup / recovery events are not commands: they clear it
                    self.record(game_id, ev.seq, ev.event, ev.player_id, ev.data or {}, before, state, unlimited)
            before = state

    def copy(self, game_id):
        """To put back later. (Of its entries only the newest can change: record().)"""
        stack = self._stacks.get(game_id)
        return stack and [*stack[:-1], {**stack[-1], "also": list(stack[-1]["also"])}]

    def put_back(self, game_id, stack):
        self._stacks.pop(game_id, None)
        if stack:
            self._stacks[game_id] = stack

    def forget(self, game_id):
        self._stacks.pop(game_id, None)
