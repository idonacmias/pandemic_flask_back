"""Undo rules (lib/undo.py). Run from back/:  python -m unittest discover tests"""
import copy
import unittest

from lib import game_logic as g
from lib.game_actions import run_action
from lib.game_logic import IllegalMove
from lib.undo import UndoStacks
from tests.test_game_logic import new_state, setup_turn


def act(stacks, state, seq, event, player_id, data):
    before = copy.deepcopy(state)
    run_action(state, event, player_id, data)
    stacks.record("G", seq, event, player_id, data, before, state)
    return before


class UndoTests(unittest.TestCase):
    def setUp(self):
        self.state = new_state()
        setup_turn(self.state, role=g.MEDIC)
        self.stacks = UndoStacks()

    def test_undo_moves_one_by_one(self):
        s0 = act(self.stacks, self.state, 1, "move_player", "p0", {"city": "Chicago"})
        s1 = act(self.stacks, self.state, 2, "move_player", "p0", {"city": "Montreal"})
        _, back = self.stacks.pop("G", "p0", "Ann")
        self.assertEqual(back["players"][0]["city"], "Chicago")
        self.assertEqual(back["actions_left"], s1["actions_left"])
        self.assertTrue(back["log"][0].startswith("↶ Ann undid:"))
        _, back = self.stacks.pop("G", "p0", "Ann")
        self.assertEqual(back["players"][0]["city"], "Atlanta")
        self.assertEqual({k: v for k, v in back.items() if k != "log"},
                         {k: v for k, v in s0.items() if k != "log"})
        with self.assertRaises(IllegalMove):
            self.stacks.pop("G", "p0", "Ann")

    def test_only_the_player_who_acted(self):
        act(self.stacks, self.state, 1, "move_player", "p0", {"city": "Chicago"})
        with self.assertRaises(IllegalMove):
            self.stacks.pop("G", "p1", "Bob")
        self.assertEqual(self.stacks.public("G")["player_id"], "p0")

    def test_drawing_cards_ends_the_history(self):
        act(self.stacks, self.state, 1, "move_player", "p0", {"city": "Chicago"})
        act(self.stacks, self.state, 2, "pass_turn", "p0", {})
        self.assertIsNone(self.stacks.public("G"))
        with self.assertRaises(IllegalMove):
            self.stacks.pop("G", "p0", "Ann")

    def test_the_last_action_draws_cards_so_it_stays(self):
        for seq, city in enumerate(("Chicago", "Atlanta", "Chicago", "Atlanta"), 1):
            self.assertEqual(self.state["phase"], g.ACTIONS)
            act(self.stacks, self.state, seq, "move_player", "p0", {"city": city})
        self.assertNotEqual(self.state["phase"], g.ACTIONS)         # the cards are drawn
        self.assertIsNone(self.stacks.public("G"))
        with self.assertRaises(IllegalMove):
            self.stacks.pop("G", "p0", "Ann")

    def test_forecast_cannot_be_undone(self):
        self.state["players"][0]["hand"] = [{"name": g.FORECAST, "type": g.EVENT, "color": None}]
        order = [c["name"] for c in self.state["infection_cards"][:6]][::-1]
        act(self.stacks, self.state, 1, "play_event", "p0", {"card": g.FORECAST, "order": order})
        self.assertIsNone(self.stacks.public("G"))

    def test_other_events_can(self):
        self.state["players"][1]["hand"] = [{"name": g.AIRLIFT, "type": g.EVENT, "color": None}]
        act(self.stacks, self.state, 1, "play_event", "p1", {"card": g.AIRLIFT, "city": "Paris", "pawn_id": "p0"})
        self.assertEqual(self.state["players"][0]["city"], "Paris")
        _, back = self.stacks.pop("G", "p1", "Bob")
        self.assertEqual(back["players"][0]["city"], "Atlanta")
        self.assertEqual(back["players"][1]["hand"][0]["name"], g.AIRLIFT)


if __name__ == "__main__":
    unittest.main()
