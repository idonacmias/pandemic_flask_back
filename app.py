import eventlet
eventlet.monkey_patch()

from flask import Flask, request, jsonify
from flask_socketio import SocketIO, join_room, leave_room, emit
from flask_cors import CORS
import uuid
from classes import Player, Lobby, Game
from dataclasses import asdict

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

# ── SOCKET EVENTS ─────────────────────────────────────────────────────────────

@socketio.on('login')
def on_login(data):
    name = data.get('name', '').strip()
    user_id = data.get("id", "").strip()
    if not name:
        emit('error', {'msg': 'Name is required'})
        return
    
    if not user_id:
        emit('error', {'msg' : 'faild to create user id, please try again'})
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
    lob_id = data.get('lobby_id')
    print(f'[start_game] {lob_id}')
    emit('switch_page', {'page' : f'/Game/{lob_id}'}, to=lob_id)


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
    for player_id in lob.members:
        player = next((player for player in players.values() if player.player_id == player_id), None)
        if player:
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

if __name__ == '__main__':
    socketio.run(app, host='0.0.0.0', port=5000, debug=True)
