"""Undo rules (lib/undo.py). Run from back/:  python -m unittest discover tests"""
import copy
import random
import unittest

from lib import game_logic as g
from lib.game_actions import run_action
from lib.game_logic import IllegalMove
from lib.undo import UndoStacks
from tests.test_event_store import cities, random_command
from tests.test_game_logic import new_state, setup_turn


def act(stacks, state, seq, event, player_id, data, unlimited=False):
    before = copy.deepcopy(state)
    run_action(state, event, player_id, data)
    stacks.record("G", seq, event, player_id, data, before, state, unlimited)
    return before


class UndoTests(unittest.TestCase):
    def setUp(self):
        self.state = new_state()
        setup_turn(self.state, role=g.MEDIC)
        self.stacks = UndoStacks()

    def test_undo_moves_one_by_one(self):
        s0 = act(self.stacks, self.state, 1, "move_player", "p0", {"city": "Chicago"})
        s1 = act(self.stacks, self.state, 2, "move_player", "p0", {"city": "Montreal"})
        _, self.state = _, back = self.stacks.pop("G", "p0", "Ann", self.state)
        self.assertEqual(back["players"][0]["city"], "Chicago")
        self.assertEqual(back["actions_left"], s1["actions_left"])
        self.assertTrue(back["log"][0].startswith("↶ Ann undid:"))
        _, back = self.stacks.pop("G", "p0", "Ann", self.state)
        self.assertEqual(back["players"][0]["city"], "Atlanta")
        self.assertEqual({k: v for k, v in back.items() if k != "log"},
                         {k: v for k, v in s0.items() if k != "log"})
        with self.assertRaises(IllegalMove):
            self.stacks.pop("G", "p0", "Ann", self.state)

    def test_only_the_player_who_acted(self):
        act(self.stacks, self.state, 1, "move_player", "p0", {"city": "Chicago"})
        with self.assertRaises(IllegalMove):
            self.stacks.pop("G", "p1", "Bob", self.state)
        self.assertEqual(self.stacks.public("G")["player_id"], "p0")

    def test_drawing_cards_ends_the_history(self):
        act(self.stacks, self.state, 1, "move_player", "p0", {"city": "Chicago"})
        act(self.stacks, self.state, 2, "pass_turn", "p0", {})
        self.assertIsNone(self.stacks.public("G"))
        with self.assertRaises(IllegalMove):
            self.stacks.pop("G", "p0", "Ann", self.state)

    def test_the_last_action_draws_cards_so_it_stays(self):
        for seq, city in enumerate(("Chicago", "Atlanta", "Chicago", "Atlanta"), 1):
            self.assertEqual(self.state["phase"], g.ACTIONS)
            act(self.stacks, self.state, seq, "move_player", "p0", {"city": city})
        self.assertNotEqual(self.state["phase"], g.ACTIONS)         # the cards are drawn
        self.assertIsNone(self.stacks.public("G"))
        with self.assertRaises(IllegalMove):
            self.stacks.pop("G", "p0", "Ann", self.state)

    def test_forecast_cannot_be_undone(self):
        self.state["players"][0]["hand"] = [{"name": g.FORECAST, "type": g.EVENT, "color": None}]
        order = [c["name"] for c in self.state["infection_cards"][:6]][::-1]
        act(self.stacks, self.state, 1, "play_event", "p0", {"card": g.FORECAST, "order": order})
        self.assertIsNone(self.stacks.public("G"))

    def test_other_events_can(self):
        self.state["players"][1]["hand"] = [{"name": g.AIRLIFT, "type": g.EVENT, "color": None}]
        act(self.stacks, self.state, 1, "play_event", "p1", {"card": g.AIRLIFT, "city": "Paris", "pawn_id": "p0"})
        self.assertEqual(self.state["players"][0]["city"], "Paris")
        _, back = self.stacks.pop("G", "p1", "Bob", self.state)
        self.assertEqual(back["players"][0]["city"], "Atlanta")
        self.assertEqual(back["players"][1]["hand"][0]["name"], g.AIRLIFT)



class UnlimitedUndoTests(unittest.TestCase):
    """The room option: any player, any command, back to the start."""

    def test_random_games_all_the_way_back(self):
        for seed in range(12):
            rng = random.Random(seed)
            state = g.new_game_state(cities(), [{"id": f"p{i}", "name": f"P{i}"} for i in range(3)], 4, seed=seed)
            stacks, states, seq = UndoStacks(), [], 0
            while len(states) < 120:
                event, pid, data = random_command(state, rng)
                before = copy.deepcopy(state)
                try:
                    run_action(state, event, pid, data)
                except IllegalMove:
                    continue
                if state["status"] != "playing":
                    state = before
                    break
                seq += 1
                stacks.record("G", seq, event, pid, data, before, state, unlimited=True)
                if event != "arrange_forecast":                             # (one step with playing it)
                    states.append(before)
            self.assertGreater(len(states), 10)
            for before in reversed(states):
                _, state = stacks.pop("G", "p2", "P2", state)           # whoever did it
                self.assertTrue(state["log"][0].startswith("↶ P2 undid: "))
                self.assertEqual(state["log"][1:], before["log"][:59])
                self.assertEqual({**state, "log": 0}, {**before, "log": 0})       # decks and all
            self.assertIsNone(stacks.public("G"))

    def test_every_event_card_comes_back_in_one_undo(self):
        """The card in its player's hand, and everything it did gone."""
        for card in g.EVENTS:
            for arranged in ((False, True) if card == g.FORECAST else (False,)):
                with self.subTest(card=card, arranged=arranged):
                    state, stacks = new_state(), UndoStacks()
                    setup_turn(state)
                    state["players"][1]["hand"] = [{"name": card, "type": g.EVENT, "color": None}]
                    act(stacks, state, 1, "move_player", "p0", {"city": "Chicago"}, True)
                    before = act(stacks, state, 2, "play_event", "p1", {
                        "card": card, "city": "Lima", "pawn_id": "p0",
                        "infection_card": state["discard_infection_cards"][0]["name"]}, True)
                    self.assertEqual(state["players"][1]["hand"], [])
                    if arranged:
                        order = [c["name"] for c in state["infection_cards"][:6]]
                        act(stacks, state, 3, "arrange_forecast", "p1", {"order": order[::-1]}, True)
                    entry, state = stacks.pop("G", "p0", "Ann", state)
                    self.assertEqual({**state, "log": 0}, {**before, "log": 0})
                    self.assertEqual(state["players"][1]["hand"][0]["name"], card)
                    self.assertEqual(state["log"], [f"↶ Ann undid: P1 plays {card}"] + before["log"])
                    self.assertEqual((entry["seq"], entry["also"]), (2, [3] if arranged else []))
                    self.assertEqual(stacks.public("G")["label"], "P0: Atlanta -> Chicago (driving)")

    def test_not_past_a_new_player_or_the_end(self):
        state, stacks = new_state(), UndoStacks()
        setup_turn(state)
        act(stacks, state, 1, "move_player", "p0", {"city": "Chicago"}, True)
        act(stacks, state, 2, "take_seat", "new", {"seat": "p1", "name": "New"}, True)
        self.assertIsNone(stacks.public("G"))
        act(stacks, state, 3, "move_player", "p0", {"city": "Atlanta"}, True)
        self.assertTrue(stacks.public("G")["anyone"])
        state["player_cards"] = []
        act(stacks, state, 4, "pass_turn", "p0", {}, True)
        self.assertEqual(state["status"], "lost")
        self.assertIsNone(stacks.public("G"))


if __name__ == "__main__":
    unittest.main()
