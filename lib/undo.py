"""Undo: take back your own actions, as long as nothing secret was revealed.

Per game, a stack of {seq, player_id, event, label, before} - the state before
each action that may be taken back. Pure Python, no Flask.

What may be undone (by the player who did it, last one first):
  * the actions (move, build, treat, share, cure, store an event)
  * event cards, except Forecast (its player has seen the top of the deck)
  * discarding down to 7 during the action phase (after sharing knowledge)
Everything else ends the undo history, because it reveals cards or involves
someone else's decision: ending the actions - also by using the last one,
whatever it was - since cards are drawn then, infecting,
discards after drawing, answering a Dispatcher request, and the end of the game.

The stack lives in memory only: after a server restart nothing can be undone.
An undo is stored in the event log like any command (event "undo"), so the
replay shows it and the recorded history never loses anything.
"""
import copy

from . import game_logic as rules

UNDO_MARK = "↶ "     # starts the "undid" log line (the replay leaves those out)

UNDOABLE = {"move_player", "build_research_station", "treat_disease", "share_knowledge",
            "discover_cure", "take_event", "play_event", "discard_card"}


def can_undo(event, data, before, after):
    """May this command (that turned `before` into `after`) be taken back?"""
    if event not in UNDOABLE or after["status"] != "playing":
        return False
    if len(after["player_cards"]) != len(before["player_cards"]):      # the last action: cards were drawn
        return False
    if event == "play_event" and data.get("card") == rules.FORECAST:
        return False
    if event == "discard_card":     # only the hand limit during the actions, not after drawing
        return before.get("resume_phase") == rules.ACTIONS
    return True


class UndoStacks:
    def __init__(self):
        self._stacks = {}           # game id -> [entry, ...]

    def record(self, game_id, seq, event, player_id, data, before, after):
        """Call after every stored command."""
        if can_undo(event, data, before, after):
            label = after["log"][0] if after.get("log") else event
            self._stacks.setdefault(game_id, []).append(
                {"seq": seq, "player_id": player_id, "event": event, "label": label, "before": before})
        else:
            self._stacks.pop(game_id, None)

    def top(self, game_id):
        stack = self._stacks.get(game_id)
        return stack[-1] if stack else None

    def pop(self, game_id, player_id, player_name):
        """The state to go back to (a new dict), or raise IllegalMove."""
        entry = self.top(game_id)
        if entry is None:
            raise rules.IllegalMove("nothing to undo - only actions since cards were last drawn can be taken back")
        if entry["player_id"] != player_id:
            raise rules.IllegalMove("only the player who did the last action can undo it")
        self._stacks[game_id].pop()
        state = copy.deepcopy(entry["before"])
        rules._log(state, f"{UNDO_MARK}{player_name} undid: {entry['label']}")
        return entry, state

    def public(self, game_id):
        """What the players may know about the next undo."""
        entry = self.top(game_id)
        return entry and {"player_id": entry["player_id"], "label": entry["label"]}

    def rebuild(self, game_id, history):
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
                    self.record(game_id, ev.seq, ev.event, ev.player_id, ev.data or {}, before, state)
            before = state

    def forget(self, game_id):
        self._stacks.pop(game_id, None)
