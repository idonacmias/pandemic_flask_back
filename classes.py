
from dataclasses import dataclass
from enum import IntEnum

Color = IntEnum('red', 'blue', 'black', 'yellow')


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
    is_creator : bool=False
    role : str=None #str after role choice


@dataclass
class GameState():
    player_turn : int
    cities : dict
    player_cards :list
    infaction_cards : list
    outbreacks : int
    infaction_rate : int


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
    
