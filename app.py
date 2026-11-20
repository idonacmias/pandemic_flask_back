import eventlet
eventlet.monkey_patch()

from flask import Flask, request, jsonify
from flask_socketio import SocketIO, join_room, leave_room, emit
from flask_cors import CORS
import uuid
from classes import Player, Lobby, Game, GameState
from dataclasses import asdict
import json
from random import shuffle
from socketio.exceptions import ConnectionRefusedError


app = Flask(__name__)
app.config['SECRET_KEY'] = 'secret!'
CORS(app, origins="*")
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='eventlet')

# In-memory store
players = {}       # player_id -> {player_id, name}
lobbies = {}     # lobby_id -> {id, name, creator_id, members: [user_id, ...]}
active_games = {} #game_id -> {id, name, creator_id, members: [user_id,...], game_state}

# ── REST ──────────────────────────────────────────────────────────────────────

@app.route('/lobbies', methods=['GET'])
def get_lobbies():
    result = []
    for lob in lobbies.values():
        creator = next((player for player in players.values() if player.player_id == lob.creator_id), None)
        lob_dict = asdict(lob)
        print(f'[lob_dict] {lob_dict}')
        result.append(lob_dict)
    
    return jsonify(result)


@app.route('/get_game/<string:lob_id>', methods=['GET'])
def get_game(lob_id):
    game = load_game(lob_id)
    if not game:
        return jsonify({'error': 'Game not found'}), 404
    return jsonify(game) 


# ── SOCKET EVENTS ─────────────────────────────────────────────────────────────

@socketio.on('login')
def on_login(data):
    name = data.get('name', '').strip()
    if not name:
        emit('error', {'msg': 'Name is required'})
        return
    
    user_id = data.get('id', '').strip()
    if user_id not in players.keys():
        print('user not in system')
        emit('error', {'msg': 'user not in system'})
        emit("move", namespace='/')
        
    players[request.sid] = Player(user_id, name, request.sid)
    emit('logged_in', {'id': user_id, 'name': name})
    print(f"[login] {name} ({user_id})")

@socketio.on('create_lobby')
def on_create_lobby(data):
    admin_player = players.get(request.sid)
    if not admin_player:
        emit('error', {'msg': 'Not logged in'})
        return
   
    lobby_name = data.get('name', '').strip()
    lobby_diff = data.get('difficulty', '')
    lobby_max_player = data.get('max_player', '')
    lobby_multy_role = data.get('multy_role', '')

    if not lobby_name:
        emit('error', {'msg': 'Lobby name required'})
        return
    
    elif not lobby_diff:
        emit('error', {'msg': 'Lobby difficulty ir required'})

    elif not lobby_max_player:
        emit('error', {'msg': 'Lobby max player is required'})

    lobby_id = str(uuid.uuid4())
    lobby = Lobby(lobby_id, 
                  lobby_name, 
                  admin_player.player_id,
                  admin_player.name,
                  [], 
                  lobby_diff, 
                  lobby_max_player, 
                  lobby_multy_role) 
    lobbies[lobby_id] = lobby
    # Broadcast updated lobby list to everyone
    socketio.emit('lobbies_updated', _lobbies_payload())
    emit('lobby_created', {'id': lobby_id, 'name': lobby_name})
    print(f"[create_lobby] {lobby_name} by {admin_player.name}")

@socketio.on('join_lobby')
def on_join_lobby(data):
    player = players.get(request.sid)
    lobby_id = data.get('lobby_id')
    if not player or lobby_id not in lobbies:
        emit('error', {'msg': 'Invalid lobby or user'})
        return
   
    lobby = lobbies[lobby_id]
    if player.player_id not in lobby.members:
        lobby.members.append(player.player_id)
   
    join_room(lobby_id)
    # Tell everyone in the room about the updated member list
    emit('room_state', _room_payload(lobby_id), to=lobby_id)
    socketio.emit('lobbies_updated', _lobbies_payload())
    print(f"[join_lobby] {player.name} joined {lobby.name}")

@socketio.on('leave_lobby')
def on_leave_lobby(data):
    player = players.get(request.sid)
    lobby_id = data.get('lobby_id')
    if not player or lobby_id not in lobbies:
        return
   
    lobby = lobbies[lobby_id]
    members = lobby.members
    if player.player_id in members:
        members.remove(player.player_id)
        if (player.player_id == lobby.creator_id and
            len(members)):
            lobby.creator_id = members[0]
        
    leave_room(lobby_id)
    # Delete lobby if empty
    if not lobby.members:
        del lobbies[lobby_id]
        socketio.emit('lobbies_updated', _lobbies_payload())
   
    else:
        emit('room_state', _room_payload(lobby_id), to=lobby_id)
        emit('lobbies_updated', _lobbies_payload())
   
    print(f"[leave_lobby] {player.name} left {lobby.name}")

@socketio.on('send_message')
def on_message(data):
    player = players.get(request.sid)
    lobby_id = data.get('lobby_id')
    text = data.get('text', '').strip()
    if not player or lobby_id not in lobbies or not text:
        return
   
    emit('new_message', {
        'user_id': player.player_id,
        'user_name': player.name,
        'text': text,
    }, to=lobby_id)

@socketio.on('disconnect')
def on_disconnect():
    player = players.pop(request.sid, None)
    if not player:
        return
   
    # Remove from all lobbies
    to_delete = []
    for lob_id, lob in lobbies.items():
        if player.player_id in lob.members:
            lob.members.remove(player.player_id)
            if not lob.members:
                to_delete.append(lob_id)
   
            else:
                emit('room_state', _room_payload(lob_id), to=lob_id)
   
    for lob_id in to_delete:
        del lobbies[lob_id]
   
    emit('lobbies_updated', _lobbies_payload())
    print(f"[disconnect] {player.name}")

@socketio.on('start_game')
def start_game(data=None):
    print(f'[start_game] data: {data}')
    lob_id = data.get('lobby_id')
    print(f'[start_game] {lob_id}')
    game = load_game(lob_id)
    print(f'[start_game] game loaded: {game is not None}')
    print(f'[start_game] game type: {type(game)}')

    emit('switch_page', {'lobby_id' : lob_id}, to=lob_id)
    emit('game_update', game, to=lob_id)

@socketio.on('move_player')
def on_move_player(data):
    player = players.get(request.sid)
    lobby_id = data.get('lobby_id')
    target_city = data.get('city')

    if not player or lobby_id not in lobbies:
        print(f"not move player - \n{player}\n{lobby_id}")
        emit('error', {'msg': 'Invalid lobby or user'})
        return

    if player.player_id not in lobbies[lobby_id].members:
        emit('error', {'msg': 'You are not in this game'})
        return

    # the server decides if the move is legal, never trust the client
    cities = _load_cities()
    current_city = cities.get(player.city)
    if not current_city or target_city not in current_city['routes']:
        emit('error', {'msg': f'{target_city} is not adjacent to {player.city}'})
        return

    player.city = target_city
    print(f'[move_player] {player.name} -> {target_city}')
    emit('game_update', load_game(lobby_id), to=lobby_id)

# ── Helpers ───────────────────────────────────────────────────────────────────

def _lobbies_payload():
    result = []
    for lob in lobbies.values():
        creator = next((player for player in players.values() if player.player_id == lob.creator_id), None)
        lob_dict = asdict(lob)
        lob_dict.update({'creator_name' : creator.name})
        result.append(lob_dict)

    print(f'[_lobbies_payload] {result}')
    return result

def _room_payload(lobby_id):
    lob = lobbies[lobby_id]
    members_detail = []
    players_lookup = {player.player_id: player for player in players.values()} 
    for player_id in lob.members:
        player = players_lookup.get(player_id)  # O(1) lookup
        if player:
            #use asdict?
            members_detail.append({
                'id': player.player_id,
                'name': player.name,
                'is_creator': player.player_id == lob.creator_id,
            })
   
    return {
        'id': lob.lobby_id,
        'name': lob.name,
        'creator_id': lob.creator_id,
        'members': members_detail,
    }

def _load_cities(file_name="new_cities"):
    with open(f'files/{file_name}.json', 'r') as file:
        return json.load(file)

# def load_game(lobby_id, file_name="new_cities"):
#     if not lobby_id in lobbies.keys():
#         print('error: lobby_id not in lobbies')
#         return None
        
#     lobby = lobbies[lobby_id]
#     with open (f'files/{file_name}.json', 'r') as file:
#         cities = json.load(file)
#         routes = calculate_routes(cities)
#         player_cards = calculate_player_cards(cities)
#         players_hands, player_cards = calculate_player_hands(player_cards, num_player=len(lobby.members))
#         game_state = GameState(player_turn = 4,
#                                cities = cities,
#                                routes = routes,
#                                players = _game_players(lobby, players_hands),
#                                player_cards = player_cards,
#                                infaction_cards = [],
#                                outbreacks = 0, 
#                                infaction_rate = 0)

#         lobby_dict = asdict(lobby)
#         game = Game(*lobby_dict.values(), game_state)
#         game_state = asdict(game.game_state)
#         active_game  = asdict(game)
#         active_game['game_state'] = game_state
#         # print(f'[active_game] {active_game}')
#         return active_game


def load_game(lobby_id, file_name="new_cities"):

    # Return existing game if already initialized
    if lobby_id in active_games:
        return active_games[lobby_id]

    if lobby_id not in lobbies:
        print('error: lobby_id not in lobbies')
        return None

    lobby = lobbies[lobby_id]

    with open(f'files/{file_name}.json', 'r') as file:
        cities = json.load(file)

    routes = calculate_routes(cities)
    player_cards = calculate_player_cards(cities)

    players_hands, player_cards = calculate_player_hands(
        player_cards,
        num_player=len(lobby.members)
    )

    game_state = GameState(
        player_turn=4,
        cities=cities,
        routes=routes,
        players=_game_players(lobby, players_hands),
        player_cards=player_cards,
        infaction_cards=[],
        outbreacks=0,
        infaction_rate=0
    )

    lobby_dict = asdict(lobby)
    game = Game(*lobby_dict.values(), game_state)

    active_game = asdict(game)

    active_games[lobby_id] = active_game

    return active_game

def calculate_routes(cities):
    routes = []
    seen = set()
    
    for city_name, city in cities.items():
        for connected_city in city['routes']:
            pair = tuple(sorted([city_name, connected_city]))
            if pair not in seen:
                seen.add(pair)
                routes.append(list(pair))
    
    return routes

def calculate_player_cards(cities):
    player_cards = []
    for name, city in cities.items():
        print(f'{name} : {type(name)}')
        print(f'{city} : {type(city)}')
        card = {'name' : name,
                'population' : city['population'],
                'color' : city['color']}
    
        player_cards.append(card)

    shuffle(player_cards)
    return player_cards


def calculate_player_hands(player_cards, num_player):
    CARD_TO_PLAYRS_RETIO = {2:4, 
                            3:3,
                            4:2}
    players_hands = []
    hand_size = CARD_TO_PLAYRS_RETIO[num_player]
    for _ in range(num_player):
        cards = player_cards[:hand_size]
        player_cards = player_cards[hand_size:]
        players_hands.append(cards)

    print(players_hands)
    return players_hands, player_cards 

def _game_players(lobby, players_hands):
    # need to give hande to player
    players_lookup = {player.player_id: player for player in players.values()}
    result = []
    for i, player_id in enumerate(lobby.members):
        player = players_lookup.get(player_id)
        if player:
            player.hand = players_hands[i]
            result.append({
                'id': player.player_id,
                'name': player.name,
                'role': player.role,
                'city': player.city,
                'hand': player.hand,
            })
        else:
            print('no player fuonde: _game_players')
    return result

if __name__ == '__main__':
    socketio.run(app, host='0.0.0.0', port=5000, debug=True)