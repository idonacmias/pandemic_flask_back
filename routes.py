"""The HTTP routes: login with a cookie, the lobby list, replays and share links."""
import os

from flask import jsonify, request

import db as store
from games import get_game, public_game
from lib.locking import locked
from replay import replay_response
from server_state import cookie_player, lobbies_payload, lobbies, active_games

COOKIE_SECURE = os.environ.get("COOKIE_SECURE") == "1"


def register_routes(app):
    # ── Login with a cookie ──────────────────────────────────────────────────
    @app.route("/login", methods=["POST"])
    def http_login():
        name = ((request.get_json(silent=True) or {}).get("name") or "").strip()
        if not name:
            return jsonify({"error": "Name is required"}), 400
        player = store.login_player(name[:80], request.cookies.get(store.SESSION_COOKIE))
        response = jsonify(player.to_dict())
        response.set_cookie(store.SESSION_COOKIE, player.session_token,
                            max_age=store.SESSION_MAX_AGE, httponly=True, samesite="Lax",
                            secure=COOKIE_SECURE or request.is_secure)
        return response

    @app.route("/me", methods=["GET"])
    def http_me():
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        return jsonify({**player.to_dict(), "games": store.games_of_player(player.id)})

    @app.route("/logout", methods=["POST"])
    def http_logout():
        store.logout_player(request.cookies.get(store.SESSION_COOKIE))
        response = jsonify({"ok": True})
        response.delete_cookie(store.SESSION_COOKIE)
        return response

    @app.route("/lobbies", methods=["GET"])
    @locked
    def get_lobbies():
        player = cookie_player()
        return jsonify(lobbies_payload(player.id if player else None))

    @app.route("/lobby/<string:lobby_id>", methods=["GET"])
    @locked
    def get_lobby(lobby_id):
        """What an invite link leads to: the room, or its game once started."""
        lobby = lobbies.get(lobby_id)
        if lobby is None:
            return jsonify({"error": "This room no longer exists"}), 404
        player = cookie_player()
        return jsonify({"id": lobby_id, "name": lobby.name, "started": lobby_id in active_games,
                        "member": bool(player and player.id in lobby.members),
                        "banned": bool(player and player.id in lobby.banned)})

    def _member_record(game_id):
        """(record, None) for a game of the logged-in player, else (None, error response)."""
        player = cookie_player()
        if player is None:
            return None, (jsonify({"error": "Not logged in"}), 401)
        record = store.db.session.get(store.GameRecordModel, game_id)
        if record is None or not store.is_member(game_id, player.id):
            return None, (jsonify({"error": "Game not found"}), 404)
        return record, None

    @app.route("/replay/<string:game_id>", methods=["GET"])
    def http_replay(game_id):
        """A recorded game, for the replay page: for the game's players, and
        once it is over for anyone logged in, unless the room was private
        (the high scores and profiles link to it). Only the players get the
        share link."""
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        record = store.db.session.get(store.GameRecordModel, game_id)
        if record is None or not store.can_watch(record, player.id):
            return jsonify({"error": "Game not found"}), 404
        if store.is_member(game_id, player.id):
            return replay_response(record, share_token=record.share_token)
        return replay_response(record, shared=True)

    # ── High scores and profiles ─────────────────────────────────────────────

    @app.route("/highscores", methods=["GET"])
    def http_high_scores():
        """The best won games. ?difficulty=4|5|6 &players=2|3|4 &limit=1..100"""
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        def number(name, allowed):
            value = request.args.get(name, type=int)
            return value if value in allowed else None
        limit = min(max(request.args.get("limit", default=20, type=int), 1), 100)
        return jsonify({"games": store.high_scores(number("difficulty", (4, 5, 6)), number("players", (2, 3, 4)),
                                                   limit, viewer_id=player.id)})

    @app.route("/player/<string:player_id>", methods=["GET"])
    def http_profile(player_id):
        """A player's profile (/player/me: your own)."""
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        profile = store.player_profile(player.id if player_id == "me" else player_id, viewer_id=player.id)
        if profile is None:
            return jsonify({"error": "No such player"}), 404
        return jsonify(profile)

    @app.route("/replay/<string:game_id>/share", methods=["POST", "DELETE"])
    def http_share(game_id):
        """POST: make (or return) the read-only link of a finished game; DELETE: stop sharing."""
        record, error = _member_record(game_id)
        if error:
            return error
        if request.method == "DELETE":
            store.unshare_game(record)
            return jsonify({"share_token": None})
        try:
            return jsonify({"share_token": store.share_game(record)})
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

    @app.route("/shared/<string:token>", methods=["GET"])
    def http_shared(token):
        """The replay of a shared finished game, for anyone with the link."""
        record = store.game_by_share_token(token)
        if record is None:
            return jsonify({"error": "This link doesn't work (any more)"}), 404
        return replay_response(record, shared=True)

    @app.route("/game/<string:game_id>/stats", methods=["GET"])
    def http_game_stats(game_id):
        """The statistics of a finished game (the game-over screen), for any
        logged-in player: once a game is over there is nothing secret in them,
        and its spectators saw it end too."""
        if cookie_player() is None:
            return jsonify({"error": "Not logged in"}), 401
        stats = store.game_stats(game_id)
        if stats is None:
            record = store.db.session.get(store.GameRecordModel, game_id)
            if record is None or record.status == "playing":
                return jsonify({"error": "No statistics: the game is not over"}), 404
            try:                        # ended before statistics existed, or saving them failed
                stats = store.save_game_stats(record)
            except (LookupError, ValueError, KeyError) as e:
                store.db.session.rollback()
                return jsonify({"error": f"This game's history is damaged: {e}"}), 500
        return jsonify(stats)

    @app.route("/get_game/<string:lob_id>", methods=["GET"])
    @locked
    def get_game_route(lob_id):
        game = get_game(lob_id)
        if game is None:
            return jsonify({"error": "Game not found"}), 404
        return jsonify(public_game(game))
