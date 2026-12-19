"""Rules tests. Run from back/:  python -m unittest discover tests"""
import copy
import json
import os
import random
import unittest

from lib import game_logic as g
from lib.game_logic import IllegalMove

CITIES_FILE = os.path.join(os.path.dirname(__file__), "..", "files", "new_cities.json")


def cities():
    with open(CITIES_FILE, encoding="utf-8") as f:
        return json.load(f)


def new_state(n=2, epidemics=4, seed=1):
    players = [{"id": f"p{i}", "name": f"P{i}"} for i in range(n)]
    return g.new_game_state(cities(), players, epidemics, rng=random.Random(seed))


def city_card(state, name):
    c = state["cities"][name]
    return {"name": name, "color": c["color"], "population": c["population"], "type": g.CITY}


def clear_board(state):
    for c in state["cities"].values():
        for color in g.COLORS:
            c["disease"][color] = 0
    state["cubes_left"] = {c: g.CUBES_PER_COLOR for c in g.COLORS}


def setup_turn(state, role=None, hand=(), city="Atlanta"):
    """Make p0 the current player with a known role, hand and city."""
    state["current_player"] = 0
    state["actions_left"] = 4
    state["phase"] = g.ACTIONS
    p = state["players"][0]
    if role:
        p["role"] = role
    p["city"] = city
    p["hand"] = [city_card(state, n) for n in hand]
    for other in state["players"][1:]:
        other["role"] = g.SCIENTIST if role != g.SCIENTIST else g.RESEARCHER
        other["hand"] = []
    return p


class SetupTests(unittest.TestCase):
    def test_setup(self):
        for n, hand in ((2, 4), (3, 3), (4, 2)):
            s = new_state(n, 5)
            self.assertEqual([len(p["hand"]) for p in s["players"]], [hand] * n)
            self.assertEqual(len({p["role"] for p in s["players"]}), n)
            self.assertEqual(sum(c["type"] == g.EPIDEMIC for c in s["player_cards"]), 5)
            self.assertEqual(len(s["player_cards"]) + n * hand, 48 + 5 + 5)
            self.assertEqual(len(s["infection_cards"]), 39)
            self.assertEqual(len(s["discard_infection_cards"]), 9)
            self.assertEqual(sum(g.CUBES_PER_COLOR - v for v in s["cubes_left"].values()), 18)
            self.assertTrue(s["cities"]["Atlanta"]["isResearchStation"])

    def test_epidemics_spread_through_deck(self):
        s = new_state(2, 6)
        deck = s["player_cards"]
        size = -(-len(deck) // 6)  # piles of at most this size, first piles largest
        positions = [i for i, c in enumerate(deck) if c["type"] == g.EPIDEMIC]
        self.assertEqual(len(positions), 6)
        self.assertLess(positions[0], size)


class RoleChoiceTests(unittest.TestCase):
    def test_chosen_roles_kept(self):
        players = [{"id": "a", "name": "A", "role": g.MEDIC}, {"id": "b", "name": "B", "role": None},
                   {"id": "c", "name": "C", "role": g.SCIENTIST}]
        for seed in range(20):
            s = g.new_game_state(cities(), [dict(p) for p in players], 4, rng=random.Random(seed))
            roles = [p["role"] for p in s["players"]]
            self.assertEqual(roles[0], g.MEDIC)
            self.assertEqual(roles[2], g.SCIENTIST)
            self.assertNotIn(roles[1], (g.MEDIC, g.SCIENTIST))   # random seat avoids chosen roles

    def test_duplicates_allowed_when_chosen(self):
        self.assertEqual(g.deal_roles([g.MEDIC, g.MEDIC]), [g.MEDIC, g.MEDIC])

    def test_unknown_role(self):
        with self.assertRaises(IllegalMove):
            g.deal_roles(["Wizard"])


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.s = new_state()
        clear_board(self.s)

    def test_drive_and_action_count(self):
        setup_turn(self.s)
        self.assertEqual(g.move_player(self.s, "p0", "Chicago"), g.DRIVING)
        self.assertEqual(self.s["actions_left"], 3)
        with self.assertRaises(IllegalMove):
            g.move_player(self.s, "p0", "Tokyo")
        self.assertEqual(self.s["actions_left"], 3)

    def test_not_your_turn(self):
        setup_turn(self.s)
        with self.assertRaises(IllegalMove):
            g.move_player(self.s, "p1", "Chicago")

    def test_direct_and_charter_flight(self):
        p = setup_turn(self.s, hand=["Tokyo", "Atlanta"])
        self.assertEqual(g.move_player(self.s, "p0", "Tokyo"), g.DIRECT_FLIGHT)
        self.assertEqual(self.s["discard_player_cards"][0]["name"], "Tokyo")
        p["city"] = "Atlanta"
        self.assertEqual(g.move_player(self.s, "p0", "Lima"), g.CHARTER_FLIGHT)
        self.assertEqual(p["hand"], [])

    def test_shuttle_flight(self):
        setup_turn(self.s)
        self.s["cities"]["Tokyo"]["isResearchStation"] = True
        self.assertEqual(g.move_player(self.s, "p0", "Tokyo"), g.SHUTTLE_FLIGHT)

    def test_build_station(self):
        p = setup_turn(self.s, hand=["Chicago"], city="Chicago")
        g.build_research_station(self.s, "p0")
        self.assertTrue(self.s["cities"]["Chicago"]["isResearchStation"])
        self.assertEqual(self.s["research_stations_left"], 4)
        self.assertEqual(p["hand"], [])

    def test_build_station_limit(self):
        setup_turn(self.s, role=g.OPERATIONS_EXPERT, city="Chicago")
        self.s["research_stations_left"] = 0
        with self.assertRaises(IllegalMove):
            g.build_research_station(self.s, "p0")
        g.build_research_station(self.s, "p0", remove_city="Atlanta")
        self.assertFalse(self.s["cities"]["Atlanta"]["isResearchStation"])
        self.assertTrue(self.s["cities"]["Chicago"]["isResearchStation"])

    def test_treat(self):
        setup_turn(self.s, role=g.SCIENTIST)
        self.s["cities"]["Atlanta"]["disease"]["Blue"] = 3
        self.s["cubes_left"]["Blue"] -= 3
        g.treat_disease(self.s, "p0", "Blue")
        self.assertEqual(self.s["cities"]["Atlanta"]["disease"]["Blue"], 2)
        self.assertEqual(self.s["cubes_left"]["Blue"], 22)

    def test_medic_treats_all(self):
        setup_turn(self.s, role=g.MEDIC)
        self.s["cities"]["Atlanta"]["disease"]["Blue"] = 3
        self.s["cubes_left"]["Blue"] -= 3
        g.treat_disease(self.s, "p0", "Blue")
        self.assertEqual(self.s["cities"]["Atlanta"]["disease"]["Blue"], 0)

    def test_share_knowledge(self):
        setup_turn(self.s, hand=["Atlanta"])
        self.s["players"][1]["city"] = "Atlanta"
        g.share_knowledge(self.s, "p0", "p1", "Atlanta", "give")
        self.assertEqual(self.s["players"][1]["hand"][0]["name"], "Atlanta")
        g.share_knowledge(self.s, "p0", "p1", "Atlanta", "take")
        self.assertEqual(self.s["players"][0]["hand"][0]["name"], "Atlanta")

    def test_share_wrong_card(self):
        setup_turn(self.s, hand=["Tokyo"])
        self.s["players"][1]["city"] = "Atlanta"
        with self.assertRaises(IllegalMove):
            g.share_knowledge(self.s, "p0", "p1", "Tokyo", "give")

    def test_researcher_gives_any(self):
        setup_turn(self.s, role=g.RESEARCHER, hand=["Tokyo"])
        self.s["players"][1]["city"] = "Atlanta"
        g.share_knowledge(self.s, "p0", "p1", "Tokyo", "give")

    def test_cure_and_eradicate(self):
        blue = ["Chicago", "Montreal", "New York", "Washington", "London"]
        setup_turn(self.s, role=g.MEDIC, hand=blue)
        g.discover_cure(self.s, "p0", "Blue")
        self.assertEqual(self.s["cures"]["Blue"], g.ERADICATED)  # no blue cubes anywhere
        self.assertEqual(len(self.s["players"][0]["hand"]), 0)

    def test_the_fourth_cure_wins_at_once(self):
        """In the middle of a turn, and on the last action with no cards left
        (drawing then would lose the game)."""
        blue = ["Chicago", "Montreal", "New York", "Washington", "London"]
        for actions_left, deck in ((4, self.s["player_cards"]), (1, [])):
            s = copy.deepcopy(self.s)
            setup_turn(s, hand=blue)
            for color in ("Red", "Yellow", "Black"):
                s["cures"][color] = g.CURED
            s["actions_left"], s["player_cards"] = actions_left, deck
            g.discover_cure(s, "p0", "Blue")
            self.assertEqual((s["status"], s["phase"]), ("won", g.GAME_OVER), actions_left)

    def test_the_cards_of_a_cure_are_discarded_in_the_order_given(self):
        """(Or a replay, in another process, could end up with another pile.)"""
        blue = ["London", "Chicago", "Washington", "Montreal", "New York"]
        for names in (blue, sorted(blue), sorted(blue, reverse=True)):
            s = copy.deepcopy(self.s)
            setup_turn(s, role=g.MEDIC, hand=blue)
            g.discover_cure(s, "p0", "Blue", names)
            self.assertEqual([c["name"] for c in s["discard_player_cards"][:5]], names[::-1])

    def test_three_cures_are_not_enough(self):
        for missing, last in zip(g.COLORS, g.COLORS[1:] + g.COLORS[:1]):
            s = copy.deepcopy(self.s)
            setup_turn(s, hand=[n for n, c in s["cities"].items() if c["color"] == last][:5])
            for color in g.COLORS:
                s["cures"][color] = g.NOT_CURED if color in (missing, last) else g.CURED
            g.discover_cure(s, "p0", last)
            self.assertNotEqual(s["cures"][last], g.NOT_CURED)
            self.assertEqual(s["status"], "playing", f"won without {missing}")

    def test_scientist_needs_four(self):
        setup_turn(self.s, role=g.SCIENTIST, hand=["Chicago", "Montreal", "New York", "Washington"])
        self.s["cities"]["Paris"]["disease"]["Blue"] = 1
        self.s["cubes_left"]["Blue"] -= 1
        g.discover_cure(self.s, "p0", "Blue")
        self.assertEqual(self.s["cures"]["Blue"], g.CURED)

    def test_cure_needs_station(self):
        setup_turn(self.s, hand=["Chicago", "Montreal", "New York", "Washington", "London"], city="Chicago")
        with self.assertRaises(IllegalMove):
            g.discover_cure(self.s, "p0", "Blue")

    def test_dispatcher(self):
        setup_turn(self.s, role=g.DISPATCHER, hand=["Tokyo"])
        self.s["players"][1]["city"] = "Lima"
        self.assertEqual(g.move_player(self.s, "p0", "Atlanta", pawn_id="p1", move_type=g.TO_PAWN), "requested")
        self.assertEqual(self.s["players"][1]["city"], "Lima")      # nothing happens before the answer
        self.assertEqual(self.s["actions_left"], 4)
        g.answer_request(self.s, "p1", True)
        self.assertEqual(self.s["players"][1]["city"], "Atlanta")
        self.assertEqual(self.s["actions_left"], 3)
        g.move_player(self.s, "p0", "Tokyo", pawn_id="p1")  # direct flight with dispatcher's card
        g.answer_request(self.s, "p1", True)
        self.assertEqual(self.s["players"][1]["city"], "Tokyo")
        self.assertEqual(self.s["players"][0]["hand"], [])

    def test_dispatcher_declined(self):
        setup_turn(self.s, role=g.DISPATCHER)
        g.move_player(self.s, "p0", "Chicago", pawn_id="p1")
        with self.assertRaises(IllegalMove):               # blocked while waiting
            g.move_player(self.s, "p0", "Chicago")
        with self.assertRaises(IllegalMove):               # only p1 may accept
            g.answer_request(self.s, "p0", True)
        g.answer_request(self.s, "p1", False)
        self.assertEqual(self.s["players"][1]["city"], "Atlanta")
        self.assertEqual(self.s["actions_left"], 4)
        self.assertIsNone(self.s["pending_request"])
        g.move_player(self.s, "p0", "Chicago", pawn_id="p1")
        g.answer_request(self.s, "p0", False)              # Dispatcher withdraws
        self.assertIsNone(self.s["pending_request"])

    def test_dispatcher_request_checked_first(self):
        setup_turn(self.s, role=g.DISPATCHER)
        with self.assertRaises(IllegalMove):               # illegal moves are not even asked
            g.move_player(self.s, "p0", "Tokyo", pawn_id="p1")
        self.assertIsNone(self.s["pending_request"])

    def test_non_dispatcher_cannot_move_others(self):
        setup_turn(self.s, role=g.MEDIC)
        with self.assertRaises(IllegalMove):
            g.move_player(self.s, "p0", "Chicago", pawn_id="p1")

    def test_ops_expert_flight(self):
        p = setup_turn(self.s, role=g.OPERATIONS_EXPERT, hand=["Tokyo", "Lima"])
        g.move_player(self.s, "p0", "Tel Aviv", move_type=g.OPERATIONS_FLIGHT, card_name="Lima")
        self.assertEqual(p["city"], "Tel Aviv")
        p["city"] = "Atlanta"
        with self.assertRaises(IllegalMove):  # once per turn
            g.move_player(self.s, "p0", "Tel Aviv", move_type=g.OPERATIONS_FLIGHT)

    def test_contingency_planner(self):
        p = setup_turn(self.s, role=g.CONTINGENCY_PLANNER)
        self.s["discard_player_cards"].insert(0, {"name": g.ONE_QUIET_NIGHT, "type": g.EVENT, "color": None})
        g.take_event(self.s, "p0", g.ONE_QUIET_NIGHT)
        self.assertEqual(p["stored_event"]["name"], g.ONE_QUIET_NIGHT)
        g.play_event(self.s, "p0", g.ONE_QUIET_NIGHT)
        self.assertIsNone(p["stored_event"])
        self.assertTrue(self.s["one_quiet_night"])
        self.assertEqual(self.s["removed_cards"][-1]["name"], g.ONE_QUIET_NIGHT)


class InfectionTests(unittest.TestCase):
    def setUp(self):
        self.s = new_state()
        clear_board(self.s)
        for p in self.s["players"]:
            p["role"] = g.SCIENTIST
            p["city"] = "Atlanta"

    def test_outbreak_chain(self):
        cities_ = self.s["cities"]
        cities_["Paris"]["disease"]["Blue"] = 3
        cities_["London"]["disease"]["Blue"] = 3
        g._infect(self.s, "Paris", "Blue")
        self.assertEqual(self.s["outbreaks"], 2)           # Paris -> London, not back
        self.assertEqual(cities_["Essen"]["disease"]["Blue"], 2)  # neighbour of both
        self.assertEqual(cities_["Madrid"]["disease"]["Blue"], 2)
        self.assertEqual(cities_["Paris"]["disease"]["Blue"], 3)

    def test_eight_outbreaks_lose(self):
        self.s["outbreaks"] = 7
        self.s["cities"]["Paris"]["disease"]["Blue"] = 3
        g._infect(self.s, "Paris", "Blue")
        self.assertEqual(self.s["status"], "lost")

    def test_out_of_cubes_lose(self):
        self.s["cubes_left"]["Red"] = 0
        g._infect(self.s, "Tokyo", "Red")
        self.assertEqual(self.s["status"], "lost")

    def test_quarantine_specialist(self):
        self.s["players"][0]["role"] = g.QUARANTINE_SPECIALIST
        g._infect(self.s, "Chicago", "Blue")   # neighbour of Atlanta
        g._infect(self.s, "Paris", "Blue")
        self.assertEqual(self.s["cities"]["Chicago"]["disease"]["Blue"], 0)
        self.assertEqual(self.s["cities"]["Paris"]["disease"]["Blue"], 1)

    def test_eradicated_not_placed(self):
        self.s["cures"]["Red"] = g.ERADICATED
        g._infect(self.s, "Tokyo", "Red", 3)
        self.assertEqual(self.s["cities"]["Tokyo"]["disease"]["Red"], 0)

    def test_epidemic(self):
        bottom = self.s["infection_cards"][-1]
        discard = len(self.s["discard_infection_cards"])
        g._epidemic(self.s)
        self.assertEqual(self.s["infection_rate"], 1)
        self.assertEqual(self.s["cities"][bottom["name"]]["disease"][bottom["color"]], 3)
        self.assertEqual(self.s["discard_infection_cards"], [])
        self.assertIn(bottom["name"], [c["name"] for c in self.s["infection_cards"][:discard + 1]])


class TurnFlowTests(unittest.TestCase):
    def test_turn_cycle(self):
        s = new_state()
        clear_board(s)
        first = s["current_player"]
        pid = s["players"][first]["id"]
        before = len(s["players"][first]["hand"])
        s["player_cards"] = [c for c in s["player_cards"] if c["type"] != g.EPIDEMIC]
        g.pass_turn(s, pid)
        self.assertEqual(s["phase"], g.INFECT)
        self.assertEqual(len(s["players"][first]["hand"]), before + 2)
        g.infect_cities(s, pid)
        self.assertEqual(s["phase"], g.ACTIONS)
        self.assertEqual(s["current_player"], (first + 1) % 2)
        self.assertEqual(len(s["discard_infection_cards"]), 11)

    def test_hand_limit(self):
        s = new_state()
        p = setup_turn(s, hand=["Chicago", "Montreal", "New York", "Washington", "London", "Paris", "Essen"])
        s["player_cards"] = [city_card(s, "Tokyo"), city_card(s, "Lima")]
        g.pass_turn(s, "p0")
        self.assertEqual(s["phase"], g.DISCARD)
        with self.assertRaises(IllegalMove):
            g.infect_cities(s, "p0")
        g.discard_card(s, "p0", "Tokyo")
        self.assertEqual(s["phase"], g.DISCARD)
        g.discard_card(s, "p0", "Lima")
        self.assertEqual(s["phase"], g.INFECT)
        self.assertEqual(len(p["hand"]), 7)

    def test_deck_runs_out(self):
        s = new_state()
        setup_turn(s)
        s["player_cards"] = [city_card(s, "Tokyo")]
        g.pass_turn(s, "p0")
        self.assertEqual(s["status"], "lost")

    def test_one_quiet_night(self):
        s = new_state()
        setup_turn(s)
        s["players"][0]["hand"] = [{"name": g.ONE_QUIET_NIGHT, "type": g.EVENT, "color": None}]
        s["player_cards"] = [city_card(s, "Tokyo"), city_card(s, "Lima")]
        g.play_event(s, "p0", g.ONE_QUIET_NIGHT)
        g.pass_turn(s, "p0")
        deck = len(s["infection_cards"])
        g.infect_cities(s, "p0")
        self.assertEqual(len(s["infection_cards"]), deck)

    def test_airlift_and_forecast_and_resilient(self):
        s = new_state()
        setup_turn(s)
        p1 = s["players"][1]
        p1["hand"] = [{"name": n, "type": g.EVENT, "color": None}
                      for n in (g.AIRLIFT, g.FORECAST, g.RESILIENT_POPULATION, g.GOVERNMENT_GRANT)]
        g.play_event(s, "p1", g.AIRLIFT, target_city="Tokyo", pawn_id="p0")  # not p1's turn: fine
        self.assertEqual(s["players"][0]["city"], "Tokyo")
        order = [c["name"] for c in s["infection_cards"][:6]][::-1]
        g.play_event(s, "p1", g.FORECAST, order=order)
        self.assertEqual([c["name"] for c in s["infection_cards"][:6]], order)
        gone = s["discard_infection_cards"][3]["name"]
        g.play_event(s, "p1", g.RESILIENT_POPULATION, infection_card=gone)
        self.assertNotIn(gone, [c["name"] for c in s["discard_infection_cards"]])
        g.play_event(s, "p1", g.GOVERNMENT_GRANT, target_city="Lima")
        self.assertTrue(s["cities"]["Lima"]["isResearchStation"])
        self.assertEqual(p1["hand"], [])


EPIDEMIC_CARD = {"name": "Epidemic", "color": None, "type": g.EPIDEMIC}
QUIET = {"name": g.ONE_QUIET_NIGHT, "type": g.EVENT, "color": None}


class EventTimingTests(unittest.TestCase):
    def setUp(self):
        self.s = new_state()
        setup_turn(self.s)
        self.s["players"][1]["hand"] = [dict(QUIET)]

    def test_no_events_after_drawing(self):
        self.s["player_cards"] = [city_card(self.s, "Tokyo"), city_card(self.s, "Lima")]
        g.pass_turn(self.s, "p0")
        self.assertEqual(self.s["phase"], g.INFECT)
        with self.assertRaises(IllegalMove):
            g.play_event(self.s, "p1", g.ONE_QUIET_NIGHT)

    def test_no_events_in_discard_after_drawing(self):
        self.s["players"][0]["hand"] = [city_card(self.s, n) for n in
                                        ("Chicago", "Montreal", "New York", "Washington", "London", "Paris", "Essen")]
        self.s["player_cards"] = [city_card(self.s, "Tokyo"), city_card(self.s, "Lima")]
        g.pass_turn(self.s, "p0")
        self.assertEqual(self.s["phase"], g.DISCARD)
        with self.assertRaises(IllegalMove):
            g.play_event(self.s, "p1", g.ONE_QUIET_NIGHT)

    def test_single_epidemic_no_window(self):
        self.s["player_cards"] = [dict(EPIDEMIC_CARD), city_card(self.s, "Lima"), city_card(self.s, "Tokyo")]
        g.pass_turn(self.s, "p0")
        self.assertEqual(self.s["phase"], g.INFECT)
        with self.assertRaises(IllegalMove):
            g.play_event(self.s, "p1", g.ONE_QUIET_NIGHT)

    def test_window_between_two_epidemics(self):
        self.s["player_cards"] = [dict(EPIDEMIC_CARD), dict(EPIDEMIC_CARD), city_card(self.s, "Lima")]
        g.pass_turn(self.s, "p0")
        self.assertEqual(self.s["phase"], g.EPIDEMIC_PAUSE)
        self.assertEqual(self.s["infection_rate"], 1)          # first epidemic resolved
        self.assertEqual(len(self.s["player_cards"]), 2)       # second still in the deck
        with self.assertRaises(IllegalMove):                   # no actions / infecting meanwhile
            g.infect_cities(self.s, "p0")
        with self.assertRaises(IllegalMove):
            g.continue_drawing(self.s, "p1")                   # only the current player continues
        g.play_event(self.s, "p1", g.ONE_QUIET_NIGHT)          # the event window
        g.continue_drawing(self.s, "p0")
        self.assertEqual(self.s["infection_rate"], 2)
        self.assertEqual(self.s["phase"], g.INFECT)
        self.assertEqual(len(self.s["player_cards"]), 1)       # Lima not drawn: 2 cards only
        self.assertTrue(self.s["one_quiet_night"])


class SecrecyTests(unittest.TestCase):
    def test_public_view_hides_decks_and_seed(self):
        s = new_state()
        view = g.public_view(s)
        for key in ("player_cards", "infection_cards", "seed"):
            self.assertNotIn(key, view)
        self.assertEqual(view["player_cards_count"], len(s["player_cards"]))
        self.assertEqual(view["infection_cards_count"], len(s["infection_cards"]))
        self.assertEqual(view["discard_infection_cards"], s["discard_infection_cards"])   # public
        text = json.dumps(view)
        self.assertNotIn(json.dumps(s["infection_cards"][0]), text.replace(json.dumps(view["discard_infection_cards"]), ""))
        self.assertIn("seed", s)                                   # the real state is untouched

    def test_forecast_peek(self):
        s = new_state()
        setup_turn(s)
        s["players"][1]["hand"] = [{"name": g.FORECAST, "type": g.EVENT, "color": None}]
        with self.assertRaises(IllegalMove):                       # holding the card isn't enough
            g.forecast_peek(s, "p1")
        g.play_event(s, "p1", g.FORECAST)                          # not p1's turn: still fine
        self.assertEqual(s["players"][1]["hand"], [])              # used up, whatever comes next
        top = [c["name"] for c in g.forecast_peek(s, "p1")]
        self.assertEqual(top, [c["name"] for c in s["infection_cards"][:6]])
        with self.assertRaises(IllegalMove):                       # only p1 sees them
            g.forecast_peek(s, "p0")
        before = copy.deepcopy(s)
        for refused in (lambda: g.move_player(s, "p0", "Chicago"), lambda: g.pass_turn(s, "p0"),
                        lambda: g.arrange_forecast(s, "p0", top), lambda: g.arrange_forecast(s, "p1", top[:5]),
                        lambda: g.arrange_forecast(s, "p1", None)):
            with self.assertRaises(IllegalMove):                   # the game waits for p1
                refused()
        self.assertEqual(s, before)
        self.assertEqual(g.move_options(s, "p0"), {})
        g.arrange_forecast(s, "p1", top[::-1])
        self.assertEqual([c["name"] for c in s["infection_cards"][:6]], top[::-1])
        g.move_player(s, "p0", "Chicago")                          # and goes on
        with self.assertRaises(IllegalMove):
            g.forecast_peek(s, "p1")

    def test_forecast_played_to_get_down_to_the_hand_limit(self):
        s = new_state()
        p = setup_turn(s, hand=["Chicago", "Montreal", "New York", "Washington", "London", "Paris", "Essen"])
        p["hand"].append({"name": g.FORECAST, "type": g.EVENT, "color": None})
        s.update(phase=g.DISCARD, pending_discard="p0", resume_phase=g.ACTIONS, actions_left=0)
        deck = len(s["player_cards"])
        g.play_event(s, "p0", g.FORECAST)
        self.assertEqual(len(s["player_cards"]), deck)             # nothing is drawn before it's arranged
        g.arrange_forecast(s, "p0", [c["name"] for c in s["infection_cards"][:6]])
        self.assertEqual(len(s["player_cards"]), deck - 2)


class RandomPlayTests(unittest.TestCase):
    """Play many random games to the end: no crashes, cube counts stay consistent."""

    def test_random_games(self):
        endings = {}
        for seed in range(150):
            rng = random.Random(seed)
            n = rng.choice([2, 3, 4])
            s = g.new_game_state(cities(), [{"id": f"p{i}", "name": f"P{i}"} for i in range(n)],
                                 rng.choice([4, 5, 6]), rng=rng)
            for _ in range(5000):
                if s["status"] != "playing":
                    break
                self._random_step(s, rng)
                for color in g.COLORS:
                    on_board = sum(c["disease"][color] for c in s["cities"].values())
                    self.assertEqual(on_board + s["cubes_left"][color], g.CUBES_PER_COLOR)
                self._check_cards(s)
            self.assertNotEqual(s["status"], "playing", f"seed {seed} never ended")
            endings[s["result"]] = endings.get(s["result"], 0) + 1
        print("\nrandom game endings:", endings)

    def _check_cards(self, s):
        """No card is ever lost or doubled, and the hand limit holds."""
        hands = [c for p in s["players"] for c in p["hand"] + [p["stored_event"]] if c]
        cards = s["player_cards"] + s["discard_player_cards"] + hands + [c for c in s["removed_cards"] if c["type"] == g.EVENT]
        self.assertEqual(sum(c["type"] == g.EPIDEMIC for c in cards), s["epidemics"])
        names = sorted(c["name"] for c in cards if c["type"] != g.EPIDEMIC)
        self.assertEqual(names, sorted(list(s["cities"]) + list(g.EVENTS)))
        infection = s["infection_cards"] + s["discard_infection_cards"] + [c for c in s["removed_cards"] if c["type"] == g.CITY]
        self.assertEqual(sorted(c["name"] for c in infection), sorted(s["cities"]))
        if s["phase"] not in (g.DISCARD, g.GAME_OVER):
            self.assertTrue(all(len(p["hand"]) <= g.HAND_LIMIT for p in s["players"]))

    def _random_step(self, s, rng):
        if s.get("pending_forecast"):
            g.arrange_forecast(s, s["pending_forecast"], [c["name"] for c in s["infection_cards"][:6]][::-1])
            return
        if s["phase"] == g.DISCARD:
            p = g._get_player(s, s["pending_discard"])
            g.discard_card(s, p["id"], rng.choice(p["hand"])["name"])
            return
        cur = g._current(s)
        if s["phase"] == g.EPIDEMIC_PAUSE:
            g.continue_drawing(s, cur["id"])
            return
        if s["phase"] == g.INFECT:
            g.infect_cities(s, cur["id"])
            return
        options = [
            lambda: g.move_player(s, cur["id"], rng.choice(list(s["cities"]))),
            lambda: g.move_player(s, cur["id"], rng.choice(s["cities"][cur["city"]]["routes"])),
            lambda: g.treat_disease(s, cur["id"]),
            lambda: g.build_research_station(s, cur["id"], rng.choice(list(s["cities"]))),
            lambda: g.discover_cure(s, cur["id"], rng.choice(g.COLORS)),
            lambda: g.share_knowledge(s, cur["id"], rng.choice(s["players"])["id"], None,
                                      rng.choice(["give", "take"])),
            lambda: g.play_event(s, cur["id"], rng.choice(list(g.EVENTS)),
                                 target_city=rng.choice(list(s["cities"]))),
            lambda: g.pass_turn(s, cur["id"]),
        ]
        for _ in range(20):
            try:
                rng.choice(options)()
                return
            except IllegalMove:
                pass
        g.pass_turn(s, cur["id"])


class MoveOptionsTests(unittest.TestCase):
    def test_options_match_the_rules(self):
        s = new_state()
        setup_turn(s, role=g.MEDIC, hand=["Paris", "Atlanta"])
        opts = g.move_options(s, "p0")["p0"]
        self.assertEqual(opts["Chicago"][0]["type"], g.DRIVING)
        self.assertEqual(opts["Paris"], [{"type": g.DIRECT_FLIGHT, "card": "Paris"},
                                         {"type": g.CHARTER_FLIGHT, "card": "Atlanta"}])
        self.assertEqual(len(opts), len(s["cities"]) - 1)        # Atlanta card: charter anywhere
        for city, ways in opts.items():                          # every option really works
            for way in ways:
                t = copy.deepcopy(s)
                g.move_player(t, "p0", city, move_type=way["type"])
                self.assertEqual(t["players"][0]["city"], city)

    def test_nothing_when_not_your_turn(self):
        s = new_state()
        setup_turn(s)
        self.assertEqual(g.move_options(s, "p1"), {})
        s["phase"] = g.INFECT
        self.assertEqual(g.move_options(s, "p0"), {})

    def test_dispatcher_gets_every_pawn(self):
        s = new_state()
        setup_turn(s, role=g.DISPATCHER)
        opts = g.move_options(s, "p0")
        self.assertEqual(set(opts), {"p0", "p1"})


if __name__ == "__main__":
    unittest.main()
