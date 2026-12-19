"""Pandemic rules only. No Flask, no SocketIO, no request/emit, no file access.

Everything here works on the plain game_state dict that is sent to the clients
(the same dict stored in server_state.active_games[lobby_id]["game_state"]).
The socket layer (game_events.py) works out WHO is asking, calls one of the
public functions below, and broadcasts the new state.  A rule violation raises
IllegalMove and leaves the state untouched.

Deck convention: index 0 is the TOP of every deck and every discard pile.
"""
import random

# ── Constants ────────────────────────────────────────────────────────────────

COLORS = ("Blue", "Yellow", "Black", "Red")
START_CITY = "Atlanta"

ACTIONS_PER_TURN = 4
HAND_LIMIT = 7
CUBES_PER_COLOR = 24
MAX_RESEARCH_STATIONS = 6
MAX_OUTBREAKS = 8
INFECTION_RATES = (2, 2, 2, 3, 3, 4, 4)   # state["infection_rate"] is an index into this
STARTING_HAND = {1: 4, 2: 4, 3: 3, 4: 2}  # 1 player is not in the rules, handy for testing

# Phases of a turn
ACTIONS = "actions"      # current player spends 4 actions
DISCARD = "discard"      # someone is over the hand limit; everything waits for them
EPIDEMIC_PAUSE = "epidemic_pause"  # between two epidemics drawn in a row: events may be played
INFECT = "infect"        # cards drawn; current player clicks "infect" (no events any more)
GAME_OVER = "game_over"

# Cure states
NOT_CURED, CURED, ERADICATED = "none", "cured", "eradicated"

# Card types
CITY, EVENT, EPIDEMIC = "city", "event", "epidemic"

# Roles
DISPATCHER = "Dispatcher"
MEDIC = "Medic"
SCIENTIST = "Scientist"
RESEARCHER = "Researcher"
OPERATIONS_EXPERT = "Operations Expert"
CONTINGENCY_PLANNER = "Contingency Planner"
QUARANTINE_SPECIALIST = "Quarantine Specialist"
ROLES = (DISPATCHER, MEDIC, SCIENTIST, RESEARCHER,
         OPERATIONS_EXPERT, CONTINGENCY_PLANNER, QUARANTINE_SPECIALIST)

# Movements
DRIVING = "driving"                # drive / ferry to an adjacent city              (free)
SHUTTLE_FLIGHT = "shuttle_flight"  # research station -> research station           (free)
DIRECT_FLIGHT = "direct_flight"    # discard the TARGET city's card, fly there
CHARTER_FLIGHT = "charter_flight"  # discard the CURRENT city's card, fly anywhere
OPERATIONS_FLIGHT = "operations_flight"  # Ops Expert: from a station, discard any city card
TO_PAWN = "to_pawn"                # Dispatcher: move a pawn to a city holding another pawn
LOCAL_FLIGHT = SHUTTLE_FLIGHT      # old name, kept so existing clients keep working

# Order tried when the client doesn't say which move it wants: free moves first.
MOVE_ORDER = (DRIVING, SHUTTLE_FLIGHT, TO_PAWN, DIRECT_FLIGHT, CHARTER_FLIGHT)

# Events
AIRLIFT = "Airlift"
FORECAST = "Forecast"
GOVERNMENT_GRANT = "Government Grant"
ONE_QUIET_NIGHT = "One Quiet Night"
RESILIENT_POPULATION = "Resilient Population"
EVENTS = {
    AIRLIFT: "Move any 1 pawn to any city.",
    FORECAST: "Look at the top 6 infection cards and rearrange them.",
    GOVERNMENT_GRANT: "Add 1 research station to any city.",
    ONE_QUIET_NIGHT: "Skip the next Infect Cities step.",
    RESILIENT_POPULATION: "Remove any 1 card in the infection discard pile from the game.",
}


class IllegalMove(Exception):
    """Raised when an action breaks the rules of the game."""


# ── Setup ────────────────────────────────────────────────────────────────────

def new_game_state(cities, players, epidemics=4, rng=None, seed=None):
    """Build a ready-to-play game_state.

    cities:    {name: {"x", "y", "color", "population", "routes", "disease"}}
    players:   [{"id", "name", "role"?}]  (1-4 of them, in turn order)
    epidemics: 4 (intro), 5 (standard) or 6 (heroic)
    seed:      makes the whole game reproducible (setup AND every later shuffle),
               which is what lets a recorded game be replayed exactly.
    """
    if seed is None:
        seed = (rng or random).randrange(2 ** 52)
    rng = rng or random.Random(seed)
    if not 1 <= len(players) <= 4:   # 1 player is a solo test mode, not in the rules
        raise IllegalMove("Pandemic needs 2 to 4 players")
    epidemics = int(epidemics or 4)
    if not 4 <= epidemics <= 6:
        raise IllegalMove("difficulty must be 4, 5 or 6 epidemic cards")

    for city in cities.values():
        city["disease"] = {color: 0 for color in COLORS}
        city["isResearchStation"] = False
    cities[START_CITY]["isResearchStation"] = True

    roles = deal_roles([p.get("role") for p in players], rng)
    game_players = [{
        "id": p["id"],
        "name": p["name"],
        "role": roles[i],
        "city": START_CITY,
        "hand": [],
        "stored_event": None,          # Contingency Planner only
    } for i, p in enumerate(players)]

    state = {
        "cities": cities,
        "routes": _routes(cities),
        "players": game_players,
        "current_player": 0,
        "player_turn": 0,              # old name of current_player
        "actions_left": ACTIONS_PER_TURN,
        "phase": ACTIONS,
        "resume_phase": None,          # phase to go back to after a discard
        "pending_discard": None,       # id of the player who must discard
        "player_cards": [],
        "discard_player_cards": [],
        "infection_cards": [],
        "discard_infection_cards": [],
        "removed_cards": [],           # Resilient Population / used stored events
        "outbreaks": 0,
        "infection_rate": 0,
        "infection_rate_value": INFECTION_RATES[0],
        "epidemics": epidemics,
        "cures": {color: NOT_CURED for color in COLORS},
        "cubes_left": {color: CUBES_PER_COLOR for color in COLORS},
        "research_stations_left": MAX_RESEARCH_STATIONS - 1,
        "one_quiet_night": False,
        "pending_request": None,       # Dispatcher waiting for a player's permission
        "cards_to_draw": 0,
        "seed": seed,                  # with epidemics_drawn: the epidemic reshuffles
        "epidemics_drawn": 0,
        "ops_flight_used": False,
        "status": "playing",           # playing | won | lost
        "result": None,
        "turn_number": 1,
        "log": [],
    }

    # Initial infections: 3 cities x 3 cubes, 3 x 2, 3 x 1.
    infection = [{"name": n, "color": c["color"], "type": CITY} for n, c in cities.items()]
    rng.shuffle(infection)
    state["infection_cards"] = infection
    for cubes in (3, 2, 1):
        for _ in range(3):
            card = state["infection_cards"].pop(0)
            state["discard_infection_cards"].insert(0, card)
            _place_cubes(state, card["name"], card["color"], cubes)
            _log(state, f"{card['name']} starts with {cubes} {card['color']} cube(s)")

    # Player deck: city + event cards, deal hands, then mix in the epidemics.
    deck = [{"name": n, "color": c["color"], "population": c["population"], "type": CITY}
            for n, c in cities.items()]
    deck += [{"name": n, "color": None, "description": d, "type": EVENT} for n, d in EVENTS.items()]
    rng.shuffle(deck)
    hand_size = STARTING_HAND[len(players)]
    for player in game_players:
        player["hand"], deck = deck[:hand_size], deck[hand_size:]
    state["player_cards"] = _add_epidemics(deck, epidemics, rng)

    # The player holding the most populous city goes first.
    def best_population(player):
        return max((c.get("population") or 0 for c in player["hand"] if c["type"] == CITY), default=0)
    first = max(range(len(game_players)), key=lambda i: best_population(game_players[i]))
    _set_current(state, first)

    _log(state, "Roles: " + ", ".join(f"{p['name']} is the {p['role']}" for p in game_players))
    _log(state, f"{_current(state)['name']} goes first")
    _medic_passive(state)
    return state


def deal_roles(chosen, rng=random):
    """chosen: one role (or None for "random") per player, in seat order.
    Random seats get roles nobody chose, when there are any left."""
    for role in chosen:
        if role and role not in ROLES:
            raise IllegalMove(f"unknown role: {role}")
    free = [r for r in ROLES if r not in chosen]
    rng.shuffle(free)
    result = []
    for role in chosen:
        if not role:
            role = free.pop() if free else rng.choice(ROLES)
        result.append(role)
    return result


def _routes(cities):
    routes, seen = [], set()
    for name, city in cities.items():
        for other in city["routes"]:
            pair = tuple(sorted((name, other)))
            if pair not in seen:
                seen.add(pair)
                routes.append(list(pair))
    return routes


def _add_epidemics(deck, epidemics, rng):
    """Split the deck into `epidemics` piles, shuffle an epidemic into each and stack
    them, bigger piles on top."""
    piles = [[] for _ in range(epidemics)]
    for i, card in enumerate(deck):
        piles[i % epidemics].append(card)
    result = []
    for pile in piles:                      # first piles are the larger ones
        pile.append({"name": "Epidemic", "color": None, "type": EPIDEMIC})
        rng.shuffle(pile)
        result += pile
    return result


# ── Small helpers ────────────────────────────────────────────────────────────

def _log(state, text):
    state["log"].insert(0, text)
    del state["log"][60:]


def _current(state):
    return state["players"][state["current_player"]]


def _set_current(state, index):
    state["current_player"] = index
    state["player_turn"] = index


def _get_player(state, player_id):
    for player in state["players"]:
        if player["id"] == player_id:
            return player
    raise IllegalMove("you are not a player in this game")


def _find_card(hand, name, card_type=None):
    for card in hand:
        if card["name"] == name and (card_type is None or card["type"] == card_type):
            return card
    return None


def _discard(state, player, card):
    player["hand"].remove(card)
    state["discard_player_cards"].insert(0, card)


def _city(state, name):
    if name not in state["cities"]:
        raise IllegalMove(f"unknown city: {name}")
    return state["cities"][name]


def _check_color(color):
    if color not in COLORS:
        raise IllegalMove(f"unknown disease color: {color}")


def _require_playing(state):
    if state["status"] != "playing":
        raise IllegalMove("the game is over")


def _require_no_forecast(state):
    """Forecast was played: everything waits until its player has put the
    cards back (they know the top of the deck meanwhile)."""
    pending = state.get("pending_forecast")       # (only there while it waits)
    if pending:
        raise IllegalMove(f"waiting for {_get_player(state, pending)['name']} to arrange the Forecast cards")


def _require_action(state, player):
    """The player must be the current player, in the action phase, with actions left."""
    _require_playing(state)
    _require_no_forecast(state)
    if state["phase"] == DISCARD:
        pending = _get_player(state, state["pending_discard"])
        raise IllegalMove(f"waiting for {pending['name']} to discard down to {HAND_LIMIT} cards")
    if state["phase"] != ACTIONS:
        raise IllegalMove("no actions left this turn: infect the cities")
    if _current(state)["id"] != player["id"]:
        raise IllegalMove(f"it is {_current(state)['name']}'s turn")
    if state["actions_left"] <= 0:
        raise IllegalMove("no actions left")
    request = state.get("pending_request")
    if request:
        asked = _get_player(state, request["pawn_id"])
        raise IllegalMove(f"waiting for {asked['name']} to answer the Dispatcher")


def _lose(state, reason):
    if state["status"] == "playing":
        state["status"] = "lost"
        state["result"] = reason
        state["phase"] = GAME_OVER
        _log(state, f"GAME LOST: {reason}")


def _win(state):
    if state["status"] == "playing":
        state["status"] = "won"
        state["result"] = "All four diseases are cured!"
        state["phase"] = GAME_OVER
        _log(state, "GAME WON: all four diseases are cured!")


# ── Cubes, infection and outbreaks ───────────────────────────────────────────

def _place_cubes(state, city_name, color, count):
    """Place cubes with no outbreak check (only used for setup)."""
    state["cities"][city_name]["disease"][color] += count
    state["cubes_left"][color] -= count


def _protected(state, city_name, color):
    """True if a role stops cubes from being placed in this city."""
    for player in state["players"]:
        if player["role"] == QUARANTINE_SPECIALIST:
            here = player["city"]
            if city_name == here or city_name in state["cities"][here]["routes"]:
                return True
        if (player["role"] == MEDIC and player["city"] == city_name
                and state["cures"][color] != NOT_CURED):
            return True
    return False


def _infect(state, city_name, color, count=1, chain=None):
    """Add `count` cubes of `color` to a city, resolving outbreaks (chain reactions
    included: a city outbreaks at most once per chain)."""
    chain = set() if chain is None else chain
    if state["status"] != "playing":
        return
    if state["cures"][color] == ERADICATED:
        _log(state, f"{city_name}: {color} is eradicated, no cube placed")
        return
    if _protected(state, city_name, color):
        _log(state, f"{city_name} is protected, no {color} cube placed")
        return

    city = state["cities"][city_name]
    for _ in range(count):
        if city["disease"][color] >= 3:
            if city_name in chain:
                return
            chain.add(city_name)
            state["outbreaks"] += 1
            _log(state, f"OUTBREAK of {color} in {city_name} ({state['outbreaks']}/{MAX_OUTBREAKS})")
            if state["outbreaks"] >= MAX_OUTBREAKS:
                _lose(state, f"{MAX_OUTBREAKS} outbreaks: the world panics")
                return
            for neighbour in city["routes"]:
                _infect(state, neighbour, color, 1, chain)
            return
        if state["cubes_left"][color] <= 0:
            _lose(state, f"ran out of {color} disease cubes")
            return
        city["disease"][color] += 1
        state["cubes_left"][color] -= 1


def _remove_cubes(state, city_name, color, count):
    city = state["cities"][city_name]
    count = min(count, city["disease"][color])
    city["disease"][color] -= count
    state["cubes_left"][color] += count
    _check_eradication(state, color)
    return count


def _check_eradication(state, color):
    if state["cures"][color] == CURED and state["cubes_left"][color] == CUBES_PER_COLOR:
        state["cures"][color] = ERADICATED
        _log(state, f"{color} disease is ERADICATED")


def _medic_passive(state):
    """The Medic removes cubes of cured diseases from her city without an action."""
    for player in state["players"]:
        if player["role"] != MEDIC:
            continue
        for color in COLORS:
            if state["cures"][color] != NOT_CURED and state["cities"][player["city"]]["disease"][color]:
                removed = _remove_cubes(state, player["city"], color, 3)
                _log(state, f"Medic clears {removed} {color} cube(s) in {player['city']}")


# ── Movement ─────────────────────────────────────────────────────────────────

def _check_driving(state, mover, pawn, target, card_name):
    if target not in state["cities"][pawn["city"]]["routes"]:
        raise IllegalMove(f"{target} is not adjacent to {pawn['city']}")
    return None


def _check_shuttle_flight(state, mover, pawn, target, card_name):
    if not state["cities"][pawn["city"]]["isResearchStation"]:
        raise IllegalMove(f"{pawn['city']} has no research station")
    if not state["cities"][target]["isResearchStation"]:
        raise IllegalMove(f"{target} has no research station")
    return None


def _check_direct_flight(state, mover, pawn, target, card_name):
    # The Dispatcher pays with HIS cards when moving another pawn.
    card = _find_card(mover["hand"], target, CITY)
    if not card:
        raise IllegalMove(f"no {target} card in hand for a direct flight")
    return card


def _check_charter_flight(state, mover, pawn, target, card_name):
    card = _find_card(mover["hand"], pawn["city"], CITY)
    if not card:
        raise IllegalMove(f"no {pawn['city']} card in hand for a charter flight")
    return card


def _check_operations_flight(state, mover, pawn, target, card_name):
    if mover["role"] != OPERATIONS_EXPERT or pawn is not mover:
        raise IllegalMove("only the Operations Expert can make that flight")
    if state["ops_flight_used"]:
        raise IllegalMove("the Operations Expert already used that flight this turn")
    if not state["cities"][pawn["city"]]["isResearchStation"]:
        raise IllegalMove(f"{pawn['city']} has no research station")
    card = _find_card(mover["hand"], card_name, CITY) if card_name else None
    if card_name and not card:
        raise IllegalMove(f"no {card_name} card in hand")
    if not card:
        card = next((c for c in mover["hand"] if c["type"] == CITY), None)
    if not card:
        raise IllegalMove("no city card to discard")
    return card


def _check_to_pawn(state, mover, pawn, target, card_name):
    if mover["role"] != DISPATCHER:
        raise IllegalMove("only the Dispatcher can move a pawn to another pawn")
    if not any(p["city"] == target for p in state["players"] if p is not pawn):
        raise IllegalMove(f"no other pawn in {target}")
    return None


MOVE_CHECKS = {
    DRIVING: _check_driving,
    SHUTTLE_FLIGHT: _check_shuttle_flight,
    DIRECT_FLIGHT: _check_direct_flight,
    CHARTER_FLIGHT: _check_charter_flight,
    OPERATIONS_FLIGHT: _check_operations_flight,
    TO_PAWN: _check_to_pawn,
}


def move_player(state, player_id, target_city, move_type=None, pawn_id=None, card_name=None):
    """Action: move a pawn using one of the Pandemic movements.

    move_type=None  -> use the first legal move, free ones before card ones.
    pawn_id         -> Dispatcher only: the pawn to move (default: his own).
    card_name       -> Operations Expert flight: which city card to discard.
    Returns the movement used.
    """
    mover = _get_player(state, player_id)
    _require_action(state, mover)
    pawn = _get_player(state, pawn_id) if pawn_id else mover
    if pawn is not mover and mover["role"] != DISPATCHER:
        raise IllegalMove("only the Dispatcher can move other pawns")
    _city(state, target_city)
    if target_city == pawn["city"]:
        raise IllegalMove(f"already in {target_city}")
    if move_type == "local_flight":
        move_type = SHUTTLE_FLIGHT
    if move_type is not None and move_type not in MOVE_CHECKS:
        raise IllegalMove(f"unknown move type: {move_type}")

    kind, card = _find_move(state, mover, pawn, target_city, move_type, card_name)

    if pawn is not mover:
        # The Dispatcher needs the pawn owner's permission: ask, and wait.
        state["pending_request"] = {
            "type": "dispatch",
            "from_id": mover["id"],
            "pawn_id": pawn["id"],
            "city": target_city,
            "move_type": kind,
            "card": card["name"] if card else None,
        }
        _log(state, f"{mover['name']} asks {pawn['name']} to move to {target_city} ({kind.replace('_', ' ')})")
        return "requested"

    _apply_move(state, mover, pawn, target_city, kind, card)
    return kind


def move_options(state, player_id):
    """Where the player can move now, for the map to highlight:
    {pawn_id: {city: [{"type": movement, "card": card to discard or None}]}}.
    Only their own pawn, or every pawn for the Dispatcher. Empty when they
    can't act. The Operations Expert's flight is listed with card None: any
    city card will do. Changes nothing."""
    try:
        mover = _get_player(state, player_id)
        _require_action(state, mover)
    except IllegalMove:
        return {}
    pawns = state["players"] if mover["role"] == DISPATCHER else [mover]
    options = {}
    for pawn in pawns:
        reach = {}
        for city in state["cities"]:
            if city == pawn["city"]:
                continue
            ways = []
            for kind in MOVE_ORDER + (OPERATIONS_FLIGHT,):
                if kind == TO_PAWN and pawn is mover and mover["role"] != DISPATCHER:
                    continue
                try:
                    card = MOVE_CHECKS[kind](state, mover, pawn, city, None)
                except IllegalMove:
                    continue
                ways.append({"type": kind, "card": None if kind == OPERATIONS_FLIGHT else (card and card["name"])})
            if ways:
                reach[city] = ways
        options[pawn["id"]] = reach
    return options


def _find_move(state, mover, pawn, target_city, move_type, card_name):
    """Which movement (and card to pay) takes the pawn there. Changes nothing."""
    reasons = []
    for kind in ((move_type,) if move_type else MOVE_ORDER):
        try:
            return kind, MOVE_CHECKS[kind](state, mover, pawn, target_city, card_name)
        except IllegalMove as reason:
            reasons.append(str(reason))
    raise IllegalMove(f"can't move {pawn['city']} -> {target_city}: " + "; ".join(reasons))


def _apply_move(state, mover, pawn, target_city, kind, card):
    if card:
        _discard(state, mover, card)
    if kind == OPERATIONS_FLIGHT:
        state["ops_flight_used"] = True
    start = pawn["city"]
    pawn["city"] = target_city
    who = pawn["name"] if pawn is mover else f"{mover['name']} moves {pawn['name']}"
    paid = f", discarding {card['name']}" if card else ""
    _log(state, f"{who}: {start} -> {target_city} ({kind.replace('_', ' ')}{paid})")
    _medic_passive(state)
    _spend_action(state)


def take_seat(state, new_id, seat_id, new_name):
    """A newcomer takes over the seat (pawn, role, hand) of a player who left.
    Not an action: it can happen at any time and costs nothing."""
    seat = next((p for p in state["players"] if p["id"] == seat_id), None)
    if seat is None:
        raise IllegalMove("no such player in this game")
    if any(p["id"] == new_id for p in state["players"]):
        raise IllegalMove("you already play in this game")
    old_name = seat["name"]
    seat["id"], seat["name"] = new_id, new_name
    for key in ("pending_discard", "pending_forecast"):
        if state.get(key) == seat_id:
            state[key] = new_id
    request = state.get("pending_request")
    if request:
        for key in ("from_id", "pawn_id"):
            if request.get(key) == seat_id:
                request[key] = new_id
    _log(state, f"{new_name} takes over {old_name}'s seat ({seat['role']})")


def answer_request(state, player_id, accept):
    """The asked player accepts/declines the Dispatcher's move; the Dispatcher
    may withdraw it (accept=False)."""
    player = _get_player(state, player_id)
    _require_playing(state)
    _require_no_forecast(state)
    request = state.get("pending_request")
    if not request:
        raise IllegalMove("there is nothing to answer")
    if player_id not in (request["pawn_id"], request["from_id"]):
        raise IllegalMove("this request is not for you")
    if accept and player_id != request["pawn_id"]:
        raise IllegalMove("only the player being moved can accept")

    state["pending_request"] = None
    if not accept:
        verb = "declines" if player_id == request["pawn_id"] else "withdraws"
        _log(state, f"{player['name']} {verb} the Dispatcher's move")
        return

    mover = _get_player(state, request["from_id"])
    pawn = _get_player(state, request["pawn_id"])
    try:
        _require_action(state, mover)
        if pawn["city"] == request["city"]:
            raise IllegalMove(f"{pawn['name']} is already in {request['city']}")
        kind, card = _find_move(state, mover, pawn, request["city"],
                                request["move_type"], request["card"])
    except IllegalMove as reason:
        _log(state, f"the Dispatcher's move is no longer possible: {reason}")
        return
    _log(state, f"{pawn['name']} agrees")
    _apply_move(state, mover, pawn, request["city"], kind, card)


# ── Other actions ────────────────────────────────────────────────────────────

def build_research_station(state, player_id, remove_city=None):
    """Action: discard the card of your city (Ops Expert: no card) and build a
    station there. With 6 stations already built, remove_city says which to move."""
    player = _get_player(state, player_id)
    _require_action(state, player)
    city = state["cities"][player["city"]]
    if city["isResearchStation"]:
        raise IllegalMove(f"{player['city']} already has a research station")

    card = None
    if player["role"] != OPERATIONS_EXPERT:
        card = _find_card(player["hand"], player["city"], CITY)
        if not card:
            raise IllegalMove(f"you need the {player['city']} card to build here")

    _place_station(state, player["city"], remove_city)
    if card:
        _discard(state, player, card)
    _log(state, f"{player['name']} builds a research station in {player['city']}")
    _spend_action(state)


def _place_station(state, city_name, remove_city):
    if state["research_stations_left"] <= 0:
        if not remove_city:
            raise IllegalMove("all 6 research stations are built: choose one to remove")
        old = _city(state, remove_city)
        if not old["isResearchStation"]:
            raise IllegalMove(f"{remove_city} has no research station")
        old["isResearchStation"] = False
        state["research_stations_left"] += 1
        _log(state, f"research station removed from {remove_city}")
    state["cities"][city_name]["isResearchStation"] = True
    state["research_stations_left"] -= 1


def treat_disease(state, player_id, color=None):
    """Action: remove 1 cube (all of them if cured, or if you are the Medic)."""
    player = _get_player(state, player_id)
    _require_action(state, player)
    disease = state["cities"][player["city"]]["disease"]
    if color is None:
        color = next((c for c in COLORS if disease[c]), None)
        if color is None:
            raise IllegalMove(f"no disease cubes in {player['city']}")
    _check_color(color)
    if disease[color] == 0:
        raise IllegalMove(f"no {color} cubes in {player['city']}")

    remove_all = player["role"] == MEDIC or state["cures"][color] != NOT_CURED
    removed = _remove_cubes(state, player["city"], color, 3 if remove_all else 1)
    _log(state, f"{player['name']} treats {removed} {color} cube(s) in {player['city']}")
    _spend_action(state)


def share_knowledge(state, player_id, other_id, card_name=None, direction="give"):
    """Action: give a city card to / take one from another player in your city.
    Normally the card must match the city you are both in; the Researcher may
    give any city card (and others may take any city card from her)."""
    player = _get_player(state, player_id)
    _require_action(state, player)
    other = _get_player(state, other_id)
    if other is player:
        raise IllegalMove("choose another player")
    if other["city"] != player["city"]:
        raise IllegalMove(f"{other['name']} is not in {player['city']}")
    if direction not in ("give", "take"):
        raise IllegalMove("direction must be give or take")

    giver, receiver = (player, other) if direction == "give" else (other, player)
    card_name = card_name or player["city"]
    card = _find_card(giver["hand"], card_name, CITY)
    if not card:
        raise IllegalMove(f"{giver['name']} has no {card_name} card")
    if card_name != player["city"] and giver["role"] != RESEARCHER:
        raise IllegalMove(f"only the {player['city']} card can be shared here "
                          "(the Researcher may give any city card)")

    giver["hand"].remove(card)
    receiver["hand"].append(card)
    _log(state, f"{giver['name']} gives {card_name} to {receiver['name']}")
    _spend_action(state)


def discover_cure(state, player_id, color=None, card_names=None):
    """Action: at a research station, discard 5 cards of one color (Scientist: 4)."""
    player = _get_player(state, player_id)
    _require_action(state, player)
    if not state["cities"][player["city"]]["isResearchStation"]:
        raise IllegalMove("you must be at a research station to discover a cure")
    needed = 4 if player["role"] == SCIENTIST else 5

    if card_names:
        # dict.fromkeys, not set(): a set's order changes between processes,
        # and the discard order has to be the same when a game is replayed
        cards = [_find_card(player["hand"], name, CITY) for name in dict.fromkeys(card_names)]
        if None in cards:
            raise IllegalMove("you don't have all of those cards")
        colors = {c["color"] for c in cards}
        if len(colors) != 1 or (color and color not in colors):
            raise IllegalMove(f"all the cards must be {color or 'the same color'}")
        color = colors.pop()
    else:
        _check_color(color)
        cards = [c for c in player["hand"] if c["type"] == CITY and c["color"] == color]

    if state["cures"][color] != NOT_CURED:
        raise IllegalMove(f"{color} is already cured")
    if len(cards) < needed:
        raise IllegalMove(f"you need {needed} {color} cards, you have {len(cards)}")
    if len(cards) > needed:
        if card_names:
            raise IllegalMove(f"choose exactly {needed} cards")
        cards = cards[:needed]

    for card in cards:
        _discard(state, player, card)
    state["cures"][color] = CURED
    _log(state, f"{player['name']} discovers the cure for {color}!")
    _check_eradication(state, color)
    _medic_passive(state)
    if all(state["cures"][c] != NOT_CURED for c in COLORS):
        state["actions_left"] -= 1
        _win(state)          # at once: not after this turn's cards are drawn (they could lose it)
        return
    _spend_action(state)


def take_event(state, player_id, card_name):
    """Contingency Planner action: take an event card from the player discard pile
    and store it on the role card (only one at a time)."""
    player = _get_player(state, player_id)
    _require_action(state, player)
    if player["role"] != CONTINGENCY_PLANNER:
        raise IllegalMove("only the Contingency Planner can do that")
    if player.get("stored_event"):
        raise IllegalMove("you already have a stored event")
    card = _find_card(state["discard_player_cards"], card_name, EVENT)
    if not card:
        raise IllegalMove(f"{card_name} is not in the player discard pile")
    state["discard_player_cards"].remove(card)
    player["stored_event"] = card
    _log(state, f"{player['name']} stores {card_name}")
    _spend_action(state)


def pass_turn(state, player_id):
    """Skip all remaining actions."""
    player = _get_player(state, player_id)
    _require_action(state, player)
    _log(state, f"{player['name']} ends their actions")
    state["actions_left"] = 1
    _spend_action(state)


# ── Turn flow ────────────────────────────────────────────────────────────────

def _spend_action(state):
    state["actions_left"] -= 1
    if state["status"] != "playing":
        return
    if _over_hand_limit(state, resume=ACTIONS):   # e.g. after share knowledge
        return
    if state["actions_left"] <= 0:
        _draw_player_cards(state)


def _over_hand_limit(state, resume):
    for player in state["players"]:
        if len(player["hand"]) > HAND_LIMIT:
            state["phase"] = DISCARD
            state["pending_discard"] = player["id"]
            if state.get("resume_phase") is None:
                state["resume_phase"] = resume
            _log(state, f"{player['name']} must discard down to {HAND_LIMIT} cards")
            return True
    return False


def _draw_player_cards(state, count=2):
    """Draw `count` player cards for the current player.

    When the 2 cards are both epidemics, play stops after the first one is
    resolved (phase EPIDEMIC_PAUSE) so events can be played; continue_drawing
    then resolves the second one."""
    player = _current(state)
    for drawn in range(count):
        if not state["player_cards"]:
            _lose(state, "the player deck ran out: time is up")
            return
        card = state["player_cards"].pop(0)
        if card["type"] == EPIDEMIC:
            _epidemic(state)
            state["discard_player_cards"].insert(0, card)
            if state["status"] != "playing":
                return
            left = count - drawn - 1
            if left and state["player_cards"] and state["player_cards"][0]["type"] == EPIDEMIC:
                state["phase"] = EPIDEMIC_PAUSE
                state["cards_to_draw"] = left
                _log(state, "Two epidemics in a row! Event cards may be played before the second one")
                return
        else:
            player["hand"].append(card)
            _log(state, f"{player['name']} draws {card['name']}")

    state["phase"] = INFECT
    state["cards_to_draw"] = 0
    _over_hand_limit(state, resume=INFECT)


def continue_drawing(state, player_id):
    """After the events window between two epidemics: draw (and resolve) the rest."""
    player = _get_player(state, player_id)
    _require_playing(state)
    _require_no_forecast(state)
    if state["phase"] != EPIDEMIC_PAUSE:
        raise IllegalMove("there is no epidemic waiting")
    if _current(state)["id"] != player["id"]:
        raise IllegalMove(f"it is {_current(state)['name']}'s turn")
    _draw_player_cards(state, state.get("cards_to_draw") or 1)


def events_allowed(state):
    """Event cards may be played during the action phase (by anyone) and between
    two epidemics drawn in a row - not after the player cards are drawn."""
    if state["status"] != "playing":
        return False
    if state["phase"] == DISCARD:
        return state.get("resume_phase") == ACTIONS
    return state["phase"] in (ACTIONS, EPIDEMIC_PAUSE)


def _epidemic_rng(state):
    """A random generator fixed by the game's seed and the epidemic number, so a
    replay (or a restored game) shuffles exactly the same way."""
    number = state.get("epidemics_drawn", 0)
    state["epidemics_drawn"] = number + 1
    seed = state.get("seed")
    return random.Random(f"{seed}:{number}") if seed is not None else random.Random()


def _epidemic(state):
    # 1. Increase
    state["infection_rate"] = min(state["infection_rate"] + 1, len(INFECTION_RATES) - 1)
    state["infection_rate_value"] = INFECTION_RATES[state["infection_rate"]]
    # 2. Infect: bottom card gets 3 cubes
    card = state["infection_cards"].pop()
    _log(state, f"EPIDEMIC in {card['name']}! Infection rate is now {state['infection_rate_value']}")
    state["discard_infection_cards"].insert(0, card)
    _infect(state, card["name"], card["color"], 3)
    # 3. Intensify: shuffle the discard pile back on top of the deck
    pile = state["discard_infection_cards"]
    _epidemic_rng(state).shuffle(pile)
    state["infection_cards"] = pile + state["infection_cards"]
    state["discard_infection_cards"] = []


def infect_cities(state, player_id):
    """End of turn: the current player flips `infection rate` infection cards,
    then play passes to the next player."""
    player = _get_player(state, player_id)
    _require_playing(state)
    if state["phase"] != INFECT:
        raise IllegalMove("it is not time to infect cities")
    if _current(state)["id"] != player["id"]:
        raise IllegalMove(f"it is {_current(state)['name']}'s turn")

    if state["one_quiet_night"]:
        state["one_quiet_night"] = False
        _log(state, "One Quiet Night: no infections")
    else:
        for _ in range(state["infection_rate_value"]):
            if not state["infection_cards"] or state["status"] != "playing":
                break
            card = state["infection_cards"].pop(0)
            state["discard_infection_cards"].insert(0, card)
            _log(state, f"{card['name']} is infected with {card['color']}")
            _infect(state, card["name"], card["color"], 1)
        if state["status"] != "playing":
            return

    _next_turn(state)


def _next_turn(state):
    _set_current(state, (state["current_player"] + 1) % len(state["players"]))
    state["actions_left"] = ACTIONS_PER_TURN
    state["phase"] = ACTIONS
    state["ops_flight_used"] = False
    state["turn_number"] += 1
    _log(state, f"--- {_current(state)['name']}'s turn ({_current(state)['role']}) ---")


def discard_card(state, player_id, card_name):
    """Discard a card while over the hand limit."""
    player = _get_player(state, player_id)
    _require_playing(state)
    _require_no_forecast(state)
    if state["phase"] != DISCARD or state["pending_discard"] != player["id"]:
        raise IllegalMove("you don't need to discard")
    card = _find_card(player["hand"], card_name)
    if not card:
        raise IllegalMove(f"no {card_name} card in hand")
    _discard(state, player, card)
    _log(state, f"{player['name']} discards {card_name}")
    _after_hand_change(state)


def _after_hand_change(state):
    """Leave the discard phase once nobody is over the hand limit."""
    if state["phase"] != DISCARD:
        return
    state["pending_discard"] = None
    resume = state["resume_phase"]
    state["resume_phase"] = None
    state["phase"] = resume
    if _over_hand_limit(state, resume):
        return
    if resume == ACTIONS and state["actions_left"] <= 0:
        _draw_player_cards(state)


# ── What the players may see ─────────────────────────────────────────────────

HIDDEN_DECKS = ("player_cards", "infection_cards")
HIDDEN_KEYS = ("seed",)   # with the seed (and this code) every shuffle can be predicted


def public_view(state):
    """The state as the players may see it: both draw piles become card counts
    (their order is secret) and the seed is left out. Discard piles, hands and
    the board are open information. Returns a new top-level dict; the nested
    values are shared with `state`, so don't change them."""
    view = {k: v for k, v in state.items() if k not in HIDDEN_DECKS + HIDDEN_KEYS}
    for key in HIDDEN_DECKS:
        view[f"{key}_count"] = len(state.get(key, []))
    return view


def forecast_peek(state, player_id):
    """The top 6 infection cards, for the player who has just played Forecast -
    the one time a player may look at the infection deck."""
    _get_player(state, player_id)
    _require_playing(state)
    if state.get("pending_forecast") != player_id:
        raise IllegalMove("play the Forecast card first")
    return [dict(c) for c in state["infection_cards"][:6]]


def _rearrange(state, order):
    top = state["infection_cards"][:6]
    if sorted(order) != sorted(c["name"] for c in top):
        raise IllegalMove("the new order must contain exactly the top 6 infection cards")
    by_name = {c["name"]: c for c in top}
    state["infection_cards"][:len(top)] = [by_name[n] for n in order]
    _log(state, "Forecast: the top of the infection deck is rearranged")


def arrange_forecast(state, player_id, order):
    """The second half of Forecast: the names of the top 6 infection cards, in
    their new order. The card is already used up: there is no way back."""
    _get_player(state, player_id)
    _require_playing(state)
    if state.get("pending_forecast") != player_id:
        raise IllegalMove("play the Forecast card first")
    _rearrange(state, order or [])
    del state["pending_forecast"]
    _after_hand_change(state)


# ── Events (any player, any time, no action) ─────────────────────────────────

def play_event(state, player_id, card_name, target_city=None, pawn_id=None,
               infection_card=None, order=None, remove_city=None):
    """Play an event card from your hand (or the Contingency Planner's stored one).

    Airlift:              pawn_id, target_city
    Government Grant:     target_city (+ remove_city when 6 stations are built)
    One Quiet Night:      -
    Resilient Population: infection_card (a city in the infection discard pile)
    Forecast:             - (then forecast_peek and arrange_forecast; with order it
                          is done at once, as in games recorded before that)
    """
    player = _get_player(state, player_id)
    _require_playing(state)
    _require_no_forecast(state)
    if not events_allowed(state):
        raise IllegalMove("event cards can't be played after the player cards are drawn "
                          "(only between two epidemics in a row)")
    if card_name not in EVENTS:
        raise IllegalMove(f"unknown event: {card_name}")
    stored = player.get("stored_event")
    from_storage = stored is not None and stored["name"] == card_name
    card = _find_card(player["hand"], card_name, EVENT)
    if not card and not from_storage:
        raise IllegalMove(f"you don't have the {card_name} card")

    if card_name == AIRLIFT:
        pawn = _get_player(state, pawn_id) if pawn_id else player
        _city(state, target_city)
        if pawn["city"] == target_city:
            raise IllegalMove(f"{pawn['name']} is already in {target_city}")
        _log(state, f"Airlift: {pawn['name']} flies to {target_city}")
        pawn["city"] = target_city
        _medic_passive(state)

    elif card_name == GOVERNMENT_GRANT:
        city = _city(state, target_city)
        if city["isResearchStation"]:
            raise IllegalMove(f"{target_city} already has a research station")
        _place_station(state, target_city, remove_city)
        _log(state, f"Government Grant: research station in {target_city}")

    elif card_name == ONE_QUIET_NIGHT:
        state["one_quiet_night"] = True
        _log(state, "One Quiet Night: the next infect step is skipped")

    elif card_name == RESILIENT_POPULATION:
        removed = _find_card(state["discard_infection_cards"], infection_card)
        if not removed:
            raise IllegalMove(f"{infection_card} is not in the infection discard pile")
        state["discard_infection_cards"].remove(removed)
        state["removed_cards"].append(removed)
        _log(state, f"Resilient Population: {infection_card} is removed from the game")

    elif card_name == FORECAST:
        if order is None:
            state["pending_forecast"] = player["id"]
        else:
            _rearrange(state, order)

    _log(state, f"{player['name']} plays {card_name}")
    if from_storage and not card:
        player["stored_event"] = None
        state["removed_cards"].append(stored)        # stored events leave the game
    else:
        _discard(state, player, card)
    if not state.get("pending_forecast"):        # (else when the cards are arranged)
        _after_hand_change(state)
