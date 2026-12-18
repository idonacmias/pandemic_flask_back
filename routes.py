"""The HTTP routes: login with a cookie, the lobby list, replays and share links."""
import os
import time

from flask import jsonify, request

import db as store
from lib import account_mail
from games import get_game, public_game
from lib.locking import locked
from replay import replay_response
from server_state import cookie_player, lobbies_payload, lobbies, active_games

COOKIE_SECURE = os.environ.get("COOKIE_SECURE") == "1"


class FailureLimit:
    """At most `tries` failures per key (address + account name) in `window`
    seconds; then the key waits until the oldest failure is old enough."""

    def __init__(self, tries=5, window=300):
        self.tries, self.window, self.failures = tries, window, {}

    def _recent(self, key):
        now = time.monotonic()
        recent = [t for t in self.failures.get(key, []) if now - t < self.window]
        if recent:
            self.failures[key] = recent
        else:
            self.failures.pop(key, None)      # (only keys with recent failures are kept)
        return recent

    def failed(self, key):
        self.failures[key] = self._recent(key) + [time.monotonic()]

    def blocked(self, key):
        return len(self._recent(key)) >= self.tries



login_limit = FailureLimit()
reset_limit = FailureLimit(tries=3, window=3600)     # reset emails: per address and per account name


def register_routes(app):
    # ── Login with a cookie ──────────────────────────────────────────────────
    def _logged_in(player, token):
        response = jsonify(player.to_dict())
        response.set_cookie(store.SESSION_COOKIE, token,
                            max_age=store.SESSION_MAX_AGE, httponly=True, samesite="Lax",
                            secure=COOKIE_SECURE or request.is_secure)
        return response

    def _body():
        return request.get_json(silent=True) or {}

    @app.route("/login", methods=["POST"])
    def http_login():
        """{name, password}: log in to an account. {name} alone: play as a guest."""
        body = _body()
        name, password = str(body.get("name") or ""), body.get("password")
        token = request.cookies.get(store.SESSION_COOKIE)
        try:
            if password is None:
                return _logged_in(*store.guest_login(name, token))
            key = (request.remote_addr, store.name_key(name))
            if login_limit.blocked(key):
                return jsonify({"error": "Too many tries: wait a few minutes"}), 429
            try:
                return _logged_in(*store.account_login(name, str(password)))
            except store.AccountError:
                login_limit.failed(key)
                raise
        except store.AccountError as e:
            return jsonify({"error": str(e)}), 400

    @app.route("/register", methods=["POST"])
    def http_register():
        """{name, password, email?, lang?}: a new account (a guest in this
        browser becomes it). With an email: a confirmation link goes there."""
        body = _body()
        email = str(body.get("email") or "").strip()
        try:
            if email:                                   # check it before making the account
                store.ask_to_confirm_email_check(email)
            player, token = store.create_account(str(body.get("name") or ""), str(body.get("password") or ""),
                                                 request.cookies.get(store.SESSION_COOKIE))
            if email:
                email, code = store.ask_to_confirm_email(player, email)
                account_mail.send_confirm(player, email, code, body.get("lang"))
        except store.AccountError as e:
            return jsonify({"error": str(e)}), 400
        return _logged_in(player, token)

    @app.route("/account/password", methods=["POST"])
    def http_change_password():
        """{old, new}: change the password of the logged-in account."""
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        if not player.is_account:
            return jsonify({"error": "Guests have no password: create an account"}), 400
        body = _body()
        try:
            store.change_password(player, body.get("old"), body.get("new"))
        except store.AccountError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"ok": True})

    @app.route("/me", methods=["GET"])
    def http_me():
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        return jsonify({**player.to_dict(), "email": player.email, "games": store.games_of_player(player.id)})

    # ── Email: confirm an address, reset a forgotten password ────────────────

    @app.route("/account/email", methods=["POST"])
    def http_set_email():
        """{email, password, lang}: send a confirmation link to this address;
        it becomes the account's when the link is opened."""
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        body = _body()
        try:
            email, code = store.ask_to_confirm_email(player, body.get("email"), str(body.get("password") or ""))
        except store.AccountError as e:
            return jsonify({"error": str(e)}), 400
        account_mail.send_confirm(player, email, code, body.get("lang"))
        return jsonify({"sent_to": email})

    @app.route("/account/email/confirm", methods=["POST"])
    def http_confirm_email():
        """{code}: the link of the confirmation email (no login needed)."""
        try:
            player = store.confirm_email(str(_body().get("code") or ""))
        except store.AccountError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"name": player.name, "email": player.email})

    @app.route("/password/forgot", methods=["POST"])
    def http_forgot():
        """{name, lang}: a name or email. If it is an account with a confirmed
        email, a reset link goes there. The answer is the same either way (it
        doesn't tell who has an account)."""
        body = _body()
        text = str(body.get("name") or "")
        address, key = request.remote_addr, ("reset", store.name_key(text))
        if not (reset_limit.blocked(address) or reset_limit.blocked(key)):
            reset_limit.failed(address)                  # counts every request
            reset_limit.failed(key)
            player, code = store.ask_to_reset(text)
            if player is not None:
                account_mail.send_reset(player, code, body.get("lang"))
        return jsonify({"ok": True})

    @app.route("/password/reset", methods=["POST"])
    def http_reset():
        """{code, password}: the link of the reset email. Logs out every
        device, then logs this browser in."""
        body = _body()
        try:
            return _logged_in(*store.reset_password(str(body.get("code") or ""), str(body.get("password") or "")))
        except store.AccountError as e:
            return jsonify({"error": str(e)}), 400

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
