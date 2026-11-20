from dataclasses import dataclass, field
from enum import IntEnum, Enum

Color = IntEnum('red', 'blue', 'black', 'yellow')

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
class City():
    name : str
    population : int
    color : Color
    desis : list 
    rauts : list
    reserch_station : bool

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
class GameState():
    player_turn : int
    cities : dict
    routes : list
    player_cards :list
    infaction_cards : list
    outbreacks : int
    infaction_rate : int
    players : list = field(default_factory=list)


@dataclass
class Lobby():
    lobby_id : str
    name : str
    creator_id : str
    creator_name : str
    members : list
    difficulty : int
    max_num_players : int
    multy_role : bool


@dataclass
class Game(Lobby):
    game_state : GameState 


@dataclass
class PlayerCard():
    name : int
    color : Color
    population : int