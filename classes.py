"""The in-memory lobby and connected-player records (the game itself is a
JSON state: see lib/game_logic.py)."""
from dataclasses import dataclass, field
from enum import Enum

START_CITY = "Atlanta"

class Role(str, Enum):
    DISPATCHER = "Dispatcher"
    MEDIC = "Medic"
    SCIENTIST = "Scientist"
    RESEARCHER = "Researcher"
    OPERATIONS_EXPERT = "Operations Expert"
    CONTINGENCY_PLANNER = "Contingency Planner"
    QUARANTINE_SPECIALIST = "Quarantine Specialist"




@dataclass
class Player():
    player_id : str
    name : str
    sid : str
    hand : list = field(default_factory=list)
    is_creator : bool=False
    role : str=Role.MEDIC.value #default role, changes after role choice
    city : str=START_CITY

@dataclass
class Lobby():
    lobby_id : str
    name : str
    creator_id : str
    creator_name : str
    members : list
    difficulty : int
    max_num_players : int
    multi_role : bool
    roles : dict = field(default_factory=dict)   # player_id -> chosen role ("" = random)
    private : bool = False                       # not in the public list: join by link only
    ready : list = field(default_factory=list)   # members (not the creator) ready to start
    banned : list = field(default_factory=list)  # removed (from the room, or from watching): can't come back
    closed : bool | None = None                  # the game: only its players may see it (None: if private)
    tutorial : bool = False                      # the game shows tips for new players
    unlimited_undo : bool = False                # anyone may take back any move (lib/undo.py)
