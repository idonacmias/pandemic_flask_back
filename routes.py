"""The HTTP routes: login with a cookie, the lobby list, replays and share links."""
import os
import secrets
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import quote, unquote

from flask import jsonify, redirect, request

import db as store
from lib import account_mail, capacity, google_login, limits
from lib.forms import free_text, read
from lib.limits import FailureLimit
from games import get_game, public_game
from lib.locking import STATE_LOCK, locked
from replay import replay_response
from server_state import (cookie_player, lobbies_payload, sids_of, lobbies, active_games, game_player_ids, is_closed,
                          why_not_see)

COOKIE_SECURE = os.environ.get("COOKIE_SECURE") == "1"
GOOGLE_COOKIE = "pandemic_google"      # state, PKCE verifier and where to go back, while at Google
GOOGLE_MINUTES = 10


@dataclass
class AccountForm:
    """The forms about accounts: each route uses the fields it needs."""
    name: str | None = free_text()
    password: str | None = free_text()
    email: str | None = free_text()
    old: str | None = free_text()           # the password now, to change it
    new: str | None = free_text()
    code: str | None = free_text()          # of a link in an email
    lang: str | None = None


# Wrong passwords. By name and address at the login, by account where one that
# is logged in gives its password; and an hour's limit, by address and by account.
login_limit = FailureLimit()
address_limit = FailureLimit(tries=20, window=3600)
reset_limit = FailureLimit(tries=3, window=3600)     # reset emails: per address and per account name


class TooManyTries(store.AccountError):
    pass


@contextmanager
def password_try(key, *hourly):
    """Around a check of a password: counts the try, and takes it back unless
    the password was wrong. Raises TooManyTries when it is not to be checked."""
    taken = []
    wrong = False
    try:
        for limit, k in [(login_limit, key), *((address_limit, k) for k in hourly)]:
            if not limit.take(k):
                if limit is login_limit:
                    raise TooManyTries("Too many tries: wait a few minutes")
                raise TooManyTries("Too many wrong passwords: try again in an hour")
            taken.append((limit, k))
        yield
    except store.WrongPassword:
        wrong = True
        raise
    finally:
        if not wrong:
            for limit, k in taken:
                limit.give_back(k)


def clear_login_limits():
    """For the tests."""
    login_limit.failures.clear()
    address_limit.failures.clear()


def register_routes(app):
    # ── Login with a cookie ──────────────────────────────────────────────────
    def _logged_in(player, token, response=None):
        response = jsonify(player.to_dict()) if response is None else response
        response.set_cookie(store.SESSION_COOKIE, token,
                            max_age=store.SESSION_MAX_AGE, httponly=True, samesite="Lax",
                            secure=COOKIE_SECURE or request.is_secure)
        return response

    def _body():
        sent = request.get_json(silent=True)
        return read(AccountForm, {} if sent is None else sent)

    @app.route("/login", methods=["POST"])
    def http_login():
        """{name, password}: log in to an account (name: its name or confirmed
        email). {name} alone: play as a guest."""
        body = _body()
        name, password = body.name or "", body.password
        token = request.cookies.get(store.SESSION_COOKIE)
        try:
            if password is None:
                with _new_player(cookie_player()):
                    return _logged_in(*store.guest_login(name, token))
            address = capacity.same_home(request.remote_addr)
            with password_try((address, store.name_key(name)), address):
                return _logged_in(*store.account_login(name, password))
        except store.AccountError as e:
            return _refused(e)

    @contextmanager
    def _new_player(current):
        """Around making a guest or an account: counts a new player (not a guest
        of this browser who changes), unless it was refused (lib/limits.py)."""
        if current is not None and not current.is_account:
            yield
            return
        address = capacity.same_home(request.remote_addr)
        if not limits.new_players.take(address):
            raise TooManyTries(limits.TOO_MANY_PLAYERS)
        try:
            yield
        except Exception:
            limits.new_players.give_back(address)
            raise

    def _refused(e):
        """An AccountError's answer: the message, and a free name if it has one."""
        answer = {"error": str(e)}
        if e.suggestion:
            answer["suggestion"] = e.suggestion
        return jsonify(answer), 429 if isinstance(e, TooManyTries) else 400

    def _current_password(player):
        """Around a check of the logged-in account's own password."""
        account = ("account", player.id)
        return password_try(account, account, capacity.same_home(request.remote_addr))

    def _logged_in_only_here(player, token):
        """After a new password: this browser's new login. The live connections
        opened with the old ones are closed; this browser's come back."""
        with STATE_LOCK:
            sids = sids_of(player.id)
        capacity.close_connections(app.extensions["socketio"], sids)
        return _logged_in(player, token)

    @app.route("/register", methods=["POST"])
    def http_register():
        """{name, password, email?, lang?}: a new account (a guest in this
        browser becomes it). With an email: a confirmation link goes there."""
        body = _body()
        email = (body.email or "").strip()
        counted = account_mail.limit.take(email, request.remote_addr) if email else None
        if email and counted is None:
            return jsonify({"error": account_mail.TOO_MANY}), 429
        try:
            if email:                                   # check it before making the account
                store.ask_to_confirm_email_check(email)
            with _new_player(cookie_player()):
                player, token = store.create_account(body.name or "", body.password or "",
                                                     request.cookies.get(store.SESSION_COOKIE))
            if email:
                email, code = store.ask_to_confirm_email(player, email)
                account_mail.send_confirm(email, code, body.lang)
        except store.AccountError as e:
            account_mail.limit.give_back(counted)       # (nothing was sent)
            return _refused(e)
        return _logged_in(player, token)

    @app.route("/account/password", methods=["POST"])
    def http_change_password():
        """{old, new}: change the password of the logged-in account. Logs out
        every other device."""
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        if not player.is_account:
            return jsonify({"error": "Guests have no password: create an account"}), 400
        if not _owner_checked(player):
            return jsonify({"error": "For safety, log in with Google again first"}), 403
        body = _body()
        try:
            with _current_password(player):
                token = store.change_password(player, body.old, body.new)
        except store.AccountError as e:
            return _refused(e)
        return _logged_in_only_here(player, token)

    def _owner_checked(player):
        """An account with a password gives it for changes like these; one
        without (Google only) must have logged in with Google just now."""
        return player.password_hash is not None or store.recent_login(request.cookies.get(store.SESSION_COOKIE))

    @app.errorhandler(413)
    def too_large(_error):
        return jsonify({"error": "That is too much text"}), 413

    @app.route("/connection", methods=["GET"])
    def http_connection():
        """Why this browser's live connection is refused now (lib/capacity.py),
        or null: {error, max_players, per_address}."""
        player = cookie_player()
        return jsonify({"error": capacity.places.refusal(player.id if player else None, request.remote_addr),
                        "max_players": capacity.places.max_players,
                        "per_address": capacity.places.per_address})

    @app.route("/me", methods=["GET"])
    def http_me():
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        return jsonify({**player.to_dict(), "email": player.email, "password": player.password_hash is not None,
                        "google": player.google_id is not None, "games": store.games_of_player(player.id)})

    # ── Log in with Google (lib/google_login.py) ─────────────────────────────

    @app.route("/auth/google", methods=["GET"])
    def http_google_enabled():
        """Is "Continue with Google" set up on this server?"""
        return jsonify({"enabled": google_login.configured()})

    def _google_callback_url():
        # (Google checks it against the addresses registered for the app)
        return request.url_root.rstrip("/") + "/auth/google/callback"

    def _safe_path(path):
        """A page of ours, or the lobbies. (Browsers read \\ as /, and leave out tabs.)"""
        ours = isinstance(path, str) and path.startswith("/") and not path.startswith("//")
        return path if ours and "\\" not in path and path.isprintable() else "/lobbies"

    def _to_page(path, error=None):
        """Back to the game's pages (PUBLIC_URL, as in the emails): to `path`,
        or with an error, to the login page, which shows it."""
        if error:
            path = f"/?next={quote(path, safe='')}&google_error={quote(error, safe='')}"
        return redirect(account_mail.public_url() + path)

    @app.route("/account/google", methods=["POST"])
    def http_connect_google():
        """{password}: the profile's "Connect Google": a code for
        /auth/google/start?link=<code> (db.ask_to_connect_google)."""
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        try:
            with _current_password(player):
                return jsonify({"code": store.ask_to_connect_google(player, _body().password or "")})
        except store.AccountError as e:
            return _refused(e)

    @app.route("/auth/google/start", methods=["GET"])
    def http_google_start():
        """?next=<page>&lang=<en|he>[&link=<code>]: off to Google's page; back
        at the callback. With link: Google is connected to this account."""
        next_page = _safe_path(request.args.get("next"))
        if not google_login.configured():
            return _to_page(next_page, "Google login isn't set up on this server")
        state, verifier = google_login.new_secrets()
        link = request.args.get("link", "")
        if not all(c.isascii() and (c.isalnum() or c in "-_") for c in link):
            link = ""
        response = redirect(google_login.auth_link(_google_callback_url(), state, verifier, request.args.get("lang")))
        response.set_cookie(GOOGLE_COOKIE, f"{state}.{verifier}.{link}.{quote(next_page, safe='')}",
                            max_age=GOOGLE_MINUTES * 60, httponly=True, samesite="Lax",
                            secure=COOKIE_SECURE or request.is_secure, path=request.script_root + "/auth/google")
        return response

    @app.route("/auth/google/callback", methods=["GET"])
    def http_google_callback():
        """Google sends the player back here: ?state&code, or ?error when
        they said no. Logs in (lib/google_login.py, db.google_login)."""
        saved = request.cookies.get(GOOGLE_COOKIE, "").split(".", 3)
        if len(saved) != 4 or not secrets.compare_digest(saved[0].encode(), request.args.get("state", "").encode()):
            return _to_page("/lobbies", "The Google login took too long: try again")
        verifier, link, next_page = saved[1], saved[2] or None, _safe_path(unquote(saved[3]))
        if request.args.get("error") or not request.args.get("code"):
            response = _to_page(next_page, "Google login was cancelled")
        else:
            try:
                claims = google_login.identity(request.args["code"], _google_callback_url(), verifier)
                player, token = store.google_login(claims, request.cookies.get(store.SESSION_COOKIE), link)
                response = _logged_in(player, token, _to_page(next_page))
            except (google_login.GoogleError, store.AccountError) as e:
                response = _to_page(next_page, str(e))
        response.delete_cookie(GOOGLE_COOKIE, path=request.script_root + "/auth/google")
        return response

    # ── Email: confirm an address, reset a forgotten password ────────────────

    @app.route("/account/email", methods=["POST"])
    def http_set_email():
        """{email, password, lang}: send a confirmation link to this address;
        it becomes the account's when the link is opened."""
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        if not _owner_checked(player):
            return jsonify({"error": "For safety, log in with Google again first"}), 403
        body = _body()
        email = (body.email or "").strip()
        counted = account_mail.limit.take(email, request.remote_addr)
        if counted is None:
            return jsonify({"error": account_mail.TOO_MANY}), 429
        try:
            with _current_password(player):
                email, code = store.ask_to_confirm_email(player, email, body.password or "")
        except store.AccountError as e:
            account_mail.limit.give_back(counted)
            return _refused(e)
        account_mail.send_confirm(email, code, body.lang)
        return jsonify({"sent_to": email})

    @app.route("/account/email/confirm", methods=["POST"])
    def http_confirm_email():
        """{code}: the link of the confirmation email (no login needed)."""
        try:
            player = store.confirm_email(_body().code or "")
        except store.AccountError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"name": player.name, "email": player.email})

    @app.route("/password/forgot", methods=["POST"])
    def http_forgot():
        """{name, lang}: a name or email. If it is an account with a confirmed
        email, a reset link goes there. The answer is the same either way (it
        doesn't tell who has an account)."""
        body = _body()
        text = body.name or ""
        address, key = capacity.same_home(request.remote_addr), ("reset", store.name_key(text))
        if not (reset_limit.blocked(address) or reset_limit.blocked(key)):
            reset_limit.failed(address)                  # counts every request
            reset_limit.failed(key)
            player, code = store.ask_to_reset(
                text, lambda email: account_mail.limit.take(email, request.remote_addr) is not None)
            if player is not None:
                account_mail.send_reset(player, code, body.lang)
        return jsonify({"ok": True})

    @app.route("/password/reset", methods=["POST"])
    def http_reset():
        """{code, password}: the link of the reset email. Logs out every
        device, then logs this browser in."""
        body = _body()
        try:
            return _logged_in_only_here(*store.reset_password(body.code or "", body.password or ""))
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
                        "banned": bool(player and player.id in lobby.banned),
                        "closed": lobby_id in active_games and is_closed(lobby)
                                  and not (player and player.id in game_player_ids(lobby_id))})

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
        """The best won games of a bracket (db.BRACKETS).
        ?bracket=classic|multi_role|unlimited_undo &difficulty=4|5|6 &players=1|2|3|4 &limit=1..100"""
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        def number(name, allowed):
            value = request.args.get(name, type=int)
            return value if value in allowed else None
        bracket = request.args.get("bracket", "classic")
        if bracket not in store.BRACKETS:
            return jsonify({"error": "No such high-score list"}), 404
        limit = min(max(request.args.get("limit", default=20, type=int), 1), 100)
        return jsonify({"games": store.high_scores(number("difficulty", (4, 5, 6)), number("players", (1, 2, 3, 4)),
                                                   limit, viewer_id=player.id, bracket=bracket)})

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
        and its spectators saw it end too. A private game's: for its players,
        and for who they let watch."""
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        if not store.may_see_stats(game_id, player.id):
            with STATE_LOCK:
                if game_id not in active_games or why_not_see(game_id, player.id):
                    return jsonify({"error": "Game not found"}), 404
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
        """A running game, for those who may see it on the game page."""
        player = cookie_player()
        if player is None:
            return jsonify({"error": "Not logged in"}), 401
        why = why_not_see(lob_id, player.id)
        if why is not None:
            return jsonify({"error": why}), 404 if why == "Game not found" else 403
        game = get_game(lob_id)
        if game is None:
            return jsonify({"error": "Game not found"}), 404
        return jsonify(public_game(game))
