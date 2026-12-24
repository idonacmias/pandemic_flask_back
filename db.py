"""SQLAlchemy persistence: players (with their login cookie) and games.

Games are EVENT SOURCED (see lib/event_store.py): every successful command is
stored as a row in game_events - the command, the changes it made to the state,
a checksum - with a full snapshot at the start and every SNAPSHOT_EVERY events.
The live game is the in-memory dict in server_state.active_games; on server
start the unfinished games are rebuilt from their events.

Check the recorded games against the current rules with:
    python -m tools.verify_games
"""
import copy
import hashlib
import json
import os
import re
import secrets
import shutil
import uuid
from datetime import datetime, timedelta, timezone

import flask_migrate
from werkzeug.security import check_password_hash, generate_password_hash
from flask import current_app
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from lib import alerts, names
from lib.event_store import apply_patch, state_hash
from lib.google_login import owns_email, verified_email
from lib.schema import rename_game

db = SQLAlchemy()

SESSION_COOKIE = "pandemic_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 30   # 30 days
SNAPSHOT_EVERY = int(os.environ.get("SNAPSHOT_EVERY", "100"))
MIGRATIONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "migrations")


def database_url(url=None):
    """DATABASE_URL as SQLAlchemy wants it. PostgreSQL addresses come as
    postgres:// or postgresql:// (Neon, Render): they get the psycopg driver."""
    url = url or os.environ.get("DATABASE_URL") or "sqlite:///pandemic.db"
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def init_db(app):
    """Point the app at the database: back/instance/pandemic.db unless
    DATABASE_URL says otherwise, e.g. a PostgreSQL address (the server and
    tools/ use this same setup)."""
    app.config["SQLALCHEMY_DATABASE_URI"] = database_url()
    if not app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite"):
        # a hosted database closes idle connections (Neon: after 5 minutes):
        # check each one before use instead of failing a request
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True, "pool_recycle": 280}
    db.init_app(app)
    Migrate(app, db, directory=MIGRATIONS_DIR)


def upgrade_database():
    """Bring the database to the latest schema (migrations/versions), in an
    app context. A SQLite file that has migrations to run is copied first, to
    <file>.before-<revision>. Returns the revision it ended at."""
    from alembic.migration import MigrationContext
    from alembic.script import ScriptDirectory

    # this thread's session may hold a read open: on PostgreSQL the changes
    # below (another connection) would wait for it forever
    db.session.remove()
    script = ScriptDirectory.from_config(current_app.extensions["migrate"].migrate.get_config(MIGRATIONS_DIR))
    head = script.get_current_head()
    with db.engine.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
    if current != head:
        path = db.engine.url.database
        if db.engine.url.get_backend_name() == "sqlite" and path and os.path.exists(path) \
                and os.path.getsize(path) > 0:
            backup = f"{path}.before-{head}"
            db.engine.dispose()
            shutil.copy2(path, backup)
            print(f"[db] migrating {current or 'unversioned'} -> {head}; backup: {backup}")
        flask_migrate.upgrade(directory=MIGRATIONS_DIR)
    return head


def _now():
    return datetime.now(timezone.utc)


# ── Tables ───────────────────────────────────────────────────────────────────

class PlayerModel(db.Model):
    __tablename__ = "players"

    id = db.Column(db.String(36), primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    name_key = db.Column(db.String(80), unique=True, index=True)    # accounts only: lib/names.key of the name
    password_hash = db.Column(db.String(255))                       # None: a guest, or an account that logs in with Google only
    email = db.Column(db.String(254))                               # confirmed address, for password resets
    email_key = db.Column(db.String(254), unique=True, index=True)  # the same, lower-cased
    google_id = db.Column(db.String(255), unique=True, index=True)  # logs in with this Google account ("sub")
    created_at = db.Column(db.DateTime(timezone=True), default=_now)
    last_seen = db.Column(db.DateTime(timezone=True), default=_now, onupdate=_now)

    @property
    def is_account(self):
        return self.password_hash is not None or self.google_id is not None

    def to_dict(self):
        return {"id": self.id, "name": self.name, "account": self.is_account}


class SessionModel(db.Model):
    """A logged-in browser: the token in its cookie. A player may have several."""
    __tablename__ = "sessions"

    token = db.Column(db.String(64), primary_key=True)
    player_id = db.Column(db.String(36), db.ForeignKey("players.id"), index=True, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=_now)
    last_seen = db.Column(db.DateTime(timezone=True), default=_now)


class GameRecordModel(db.Model):
    """One game: its lobby settings and a small summary (for lists)."""
    __tablename__ = "game_records"

    lobby_id = db.Column(db.String(36), primary_key=True)
    name = db.Column(db.String(80))
    lobby = db.Column(db.JSON, nullable=False)          # the Lobby fields
    status = db.Column(db.String(16), default="playing", index=True)   # playing | won | lost
    result = db.Column(db.String(200))
    turn_number = db.Column(db.Integer, default=1)
    summary_players = db.Column(db.JSON)                # [{name, role}]
    last_seq = db.Column(db.Integer, default=0)
    share_token = db.Column(db.String(43), unique=True, index=True)   # read-only replay link (finished games)
    created_at = db.Column(db.DateTime(timezone=True), default=_now)
    updated_at = db.Column(db.DateTime(timezone=True), default=_now, onupdate=_now)

    members = db.relationship("GameMemberModel", cascade="all, delete-orphan", backref="game")
    events = db.relationship("GameEventModel", cascade="all, delete-orphan", backref="game",
                             order_by="GameEventModel.seq", lazy="dynamic")

    def summary(self):
        return {
            "lobby_id": self.lobby_id,
            "name": self.name,
            "status": self.status,
            "result": self.result,
            "turn_number": self.turn_number,
            "players": self.summary_players or [],
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class GameEventModel(db.Model):
    """One change of a game. seq 0 is the setup (with its inputs and a snapshot)."""
    __tablename__ = "game_events"
    __table_args__ = (db.UniqueConstraint("game_id", "seq"),)

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    game_id = db.Column(db.String(36), db.ForeignKey("game_records.lobby_id"), index=True, nullable=False)
    seq = db.Column(db.Integer, nullable=False)
    event = db.Column(db.String(40), nullable=False)    # socket event name / start_game / legacy_import
    player_id = db.Column(db.String(36))
    # none_as_null: store None as SQL NULL (not the JSON text "null"), so
    # "snapshot IS NOT NULL" really finds the events that have one
    data = db.Column(db.JSON(none_as_null=True))        # the command payload (setup inputs for seq 0)
    changes = db.Column(db.JSON(none_as_null=True))     # patch: state before -> state after
    state_hash = db.Column(db.String(64))               # checksum of the state after
    snapshot = db.Column(db.JSON(none_as_null=True))    # full state after, now and then
    created_at = db.Column(db.DateTime(timezone=True), default=_now)

    def to_dict(self):
        return {"seq": self.seq, "event": self.event, "player_id": self.player_id,
                "data": self.data, "changes": self.changes, "state_hash": self.state_hash,
                "snapshot": self.snapshot,
                "created_at": self.created_at.isoformat() if self.created_at else None}


class GameMemberModel(db.Model):
    """Which players are in which game (to list a player's games)."""
    __tablename__ = "game_members"

    game_id = db.Column(db.String(36), db.ForeignKey("game_records.lobby_id"), primary_key=True)
    player_id = db.Column(db.String(36), db.ForeignKey("players.id"), primary_key=True)


class GameStatsModel(db.Model):
    """The statistics of a finished game (lib/game_stats.py). The columns are
    what a high-score list sorts and filters on; `stats` holds everything.
    Kept for good: they outlive the game's record (cleanup_old_games), so
    they have their own copy of its name, privacy and players."""
    __tablename__ = "game_stats"

    lobby_id = db.Column(db.String(36), primary_key=True)
    name = db.Column(db.String(80))                                  # the room's name
    private = db.Column(db.Boolean, nullable=False, default=False)
    status = db.Column(db.String(16), nullable=False, index=True)    # won | lost
    score = db.Column(db.Integer, index=True)                        # won games only
    difficulty = db.Column(db.Integer, index=True)                   # epidemic cards
    player_count = db.Column(db.Integer)
    multi_role = db.Column(db.Boolean)                               # the room's settings
    unlimited_undo = db.Column(db.Boolean)                           # (None: not known, an old game
    tutorial = db.Column(db.Boolean)                                 #  whose record is gone)
    turns = db.Column(db.Integer)
    outbreaks = db.Column(db.Integer)
    duration_seconds = db.Column(db.Integer)
    finished_at = db.Column(db.DateTime(timezone=True), index=True)
    stats = db.Column(db.JSON, nullable=False)


STATS_SETTINGS = ("multi_role", "unlimited_undo", "tutorial")

# The high scores are ranked in brackets that never mix: with unlimited undo
# one can try again until it works, whatever the other settings, so those
# games only compete with each other.
BRACKETS = {
    "classic": lambda: (GameStatsModel.unlimited_undo.isnot(True), GameStatsModel.multi_role.isnot(True)),
    "multi_role": lambda: (GameStatsModel.unlimited_undo.isnot(True), GameStatsModel.multi_role.is_(True)),
    "unlimited_undo": lambda: (GameStatsModel.unlimited_undo.is_(True),),
}


class StatsMemberModel(db.Model):
    """The players of a finished game, for profiles (game_members goes with
    the game's record; this stays with its statistics)."""
    __tablename__ = "game_stats_members"

    game_id = db.Column(db.String(36), db.ForeignKey("game_stats.lobby_id"), primary_key=True)
    player_id = db.Column(db.String(36), db.ForeignKey("players.id"), primary_key=True)


class WaitingLobbyModel(db.Model):
    """A lobby that has not started its game yet, so it survives a restart.
    (Once the game starts, the game record takes over.)"""
    __tablename__ = "waiting_lobbies"

    lobby_id = db.Column(db.String(36), primary_key=True)
    data = db.Column(db.JSON, nullable=False)           # the Lobby fields
    updated_at = db.Column(db.DateTime(timezone=True), default=_now, onupdate=_now)


def save_waiting_lobby(lobby_dict):
    row = db.session.get(WaitingLobbyModel, lobby_dict["lobby_id"])
    if row is None:
        db.session.add(WaitingLobbyModel(lobby_id=lobby_dict["lobby_id"], data=lobby_dict))
    else:
        row.data = lobby_dict
    db.session.commit()


def delete_waiting_lobby(lobby_id):
    row = db.session.get(WaitingLobbyModel, lobby_id)
    if row is not None:
        db.session.delete(row)
        db.session.commit()


def waiting_lobbies():
    return [row.data for row in WaitingLobbyModel.query.all()]


# ── Players ──────────────────────────────────────────────────────────────────

def player_by_token(token):
    """The player logged in with this session token, or None. A session
    ends with its cookie (SESSION_MAX_AGE after the login), here too: an old
    cookie kept somewhere doesn't log anyone in."""
    if not token:
        return None
    session = db.session.get(SessionModel, token)
    if session is None or _expired_session(session):
        return None
    return db.session.get(PlayerModel, session.player_id)


def _expired_session(session):
    created = session.created_at
    if created is None:
        return False
    created = created if created.tzinfo else created.replace(tzinfo=timezone.utc)
    return created < _now() - timedelta(seconds=SESSION_MAX_AGE)


def cleanup_logins(now=None):
    """Delete the sessions past SESSION_MAX_AGE and the email links past
    their time (run daily with the old games). Returns how many went."""
    now = now or _now()
    sessions = SessionModel.query.filter(SessionModel.created_at < now - timedelta(seconds=SESSION_MAX_AGE)).delete()
    links = EmailTokenModel.query.filter(EmailTokenModel.expires_at < now).delete()
    db.session.commit()
    return sessions + links


def _new_session(player):
    token = secrets.token_urlsafe(32)
    db.session.add(SessionModel(token=token, player_id=player.id))
    return token


class EmailTokenModel(db.Model):
    """A link sent by email (confirm an address, reset a password): only the
    hash of its code is kept, it works once and until expires_at."""
    __tablename__ = "email_tokens"

    token_hash = db.Column(db.String(64), primary_key=True)
    player_id = db.Column(db.String(36), db.ForeignKey("players.id"), index=True, nullable=False)
    purpose = db.Column(db.String(16), nullable=False)          # confirm | reset
    email = db.Column(db.String(254))                           # confirm: the address being confirmed
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)


class AccountError(ValueError):
    """A login or sign-up that can't be done; the message is for the player.
    suggestion: a free name to offer instead, when the name was taken."""

    def __init__(self, message, suggestion=None):
        super().__init__(message)
        self.suggestion = suggestion


class WrongPassword(AccountError):
    """(The routes count these: routes.password_try.)"""


NAME_MAX = 32
PASSWORD_MIN = 8
PASSWORD_MAX = 200


NAME_KEY_MAX = 80      # (of the column: one character may stand for many)
name_key = names.key


def player_name(player_id):
    """A player's name, connected or not ("?" if there is no such player)."""
    player = db.session.get(PlayerModel, player_id)
    return player.name if player is not None else "?"


def account_by_name(name):
    return PlayerModel.query.filter_by(name_key=name_key(name)).first()


def _clean_name(name):
    name = names.clean(name)
    if not name:
        raise AccountError("Name is required")
    if len(name) > NAME_MAX or len(name_key(name)) > NAME_KEY_MAX:
        raise AccountError(f"Name: at most {NAME_MAX} characters")
    return name


def _guests_holding(name, me=None):
    """The other guests who have this name: a guest holds it while logged in
    (a visit; their login ends when they go: lobby_events.GUEST_GRACE, or log out)."""
    logged_in = db.session.query(SessionModel.token).filter(SessionModel.player_id == PlayerModel.id).exists()
    # (compared here, not in the database: SQLite's lower() knows English letters only)
    rows = PlayerModel.query.filter(PlayerModel.password_hash.is_(None), PlayerModel.google_id.is_(None),
                                    logged_in).all()
    return [p for p in rows if p is not me and name_key(p.name) == name_key(name)]


def _name_in_use(name, me=None):
    owner = account_by_name(name)
    return (owner is not None and owner is not me) or bool(_guests_holding(name, me))


def name_suggestion(wanted, me=None):
    """A free name like the wanted one: Bob2, Bob3..."""
    base, n = names.clean(str(wanted or ""))[:NAME_MAX] or "Player", 2
    while True:
        name = f"{base[:NAME_MAX - len(str(n))].rstrip()}{n}"
        if not _name_in_use(name, me):
            return name
        n += 1


def end_guest_visits(player_ids):
    """These guests are gone: their logins end (back, they are new guests),
    and their names are free. Accounts among them stay logged in."""
    guests = db.session.query(PlayerModel.id).filter(PlayerModel.id.in_(list(player_ids)),
                                                     PlayerModel.password_hash.is_(None),
                                                     PlayerModel.google_id.is_(None))
    SessionModel.query.filter(SessionModel.player_id.in_(guests.scalar_subquery())).delete(synchronize_session=False)
    db.session.commit()


def logged_in_guests():
    """The ids of the guests with a login (after a restart: who may come back)."""
    rows = db.session.query(SessionModel.player_id).join(PlayerModel, PlayerModel.id == SessionModel.player_id) \
        .filter(PlayerModel.password_hash.is_(None), PlayerModel.google_id.is_(None)).distinct()
    return {player_id for (player_id,) in rows}


def guest_login(name, token=None):
    """Play as a guest with this name: the guest of this browser keeps its
    profile (renamed), otherwise a new guest. A name that belongs to an
    account, or that another guest holds (_guests_holding), is refused, with
    a free one suggested. Returns (player, token)."""
    name = _clean_name(name)
    owner = account_by_name(name)
    current = player_by_token(token)
    me = current if current is not None and not current.is_account else None    # (an account here: a new guest)
    if owner is not None:                # (its own browser too: "Play as guest" there makes a new guest)
        raise AccountError("That name belongs to an account: log in, or choose another name",
                           name_suggestion(name, me))
    if _guests_holding(name, me):
        raise AccountError("That name is taken", name_suggestion(name, me))
    if current is not None and not current.is_account:
        current.name = name
        db.session.commit()
        return current, token
    if current is not None:              # was logged in to an account here: not any more
        logout_player(token)
    player = PlayerModel(id=str(uuid.uuid4()), name=name)
    db.session.add(player)
    token = _new_session(player)
    db.session.commit()
    return player, token


def create_account(name, password, token=None):
    """A new account. If this browser plays as a guest, that guest becomes
    the account (its games and statistics stay). Returns (player, token)."""
    name = _clean_name(name)
    if not PASSWORD_MIN <= len(password or "") <= PASSWORD_MAX:
        raise AccountError(f"Password: at least {PASSWORD_MIN} characters")
    current = player_by_token(token)
    if account_by_name(name) is not None:
        raise AccountError("That name is taken", name_suggestion(name, current))
    if current is not None and not current.is_account:
        player = current
    else:
        player = PlayerModel(id=str(uuid.uuid4()))
        db.session.add(player)
        token = None
    player.name, player.name_key = name, name_key(name)
    player.password_hash = generate_password_hash(password)
    if token is None:
        token = _new_session(player)
    _commit_or("That name is taken")          # someone took it in the same moment
    return player, token


def _commit_or(message):
    """Commit; a unique name or email taken meanwhile (by a request at the
    same moment) becomes an AccountError with this message."""
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise AccountError(message) from None


def account_login(name_or_email, password):
    """Log in to an account by its name or confirmed email: a new session
    (other devices stay logged in). Returns (player, token)."""
    text = (name_or_email or "").strip()
    is_email = "@" in text
    # A name may have an @ too, even be someone else's email: the password
    # tells which of the two accounts is meant.
    found = [p for p in (_email_owner(text) if is_email else None, account_by_name(text)) if p is not None]
    player = next((p for p in found if p.password_hash and check_password_hash(p.password_hash, password or "")), None)
    if player is None:
        if found and all(p.password_hash is None for p in found):
            raise WrongPassword("This account logs in with Google")
        raise WrongPassword("Wrong email or password. An email works only after you confirm it: until then, use your name"
                            if is_email else "Wrong name or password")
    token = _new_session(player)
    db.session.commit()
    return player, token


def change_password(player, old, new):
    """A new password; the old one must be given, unless the account had none
    (it logs in with Google: then this adds a password). Every login ends, on
    all devices (someone else may be in); returns a new one for this browser."""
    if player.password_hash is not None and not check_password_hash(player.password_hash, old or ""):
        raise WrongPassword("Wrong password")
    if not PASSWORD_MIN <= len(new or "") <= PASSWORD_MAX:
        raise AccountError(f"Password: at least {PASSWORD_MIN} characters")
    token = _set_password(player, new)
    db.session.commit()
    return token


def _set_password(player, password):
    """The new password ends every login, and every link sent before (whoever
    knew the old one may have asked for one to their own address). Returns a new login."""
    player.password_hash = generate_password_hash(password)
    SessionModel.query.filter_by(player_id=player.id).delete()
    EmailTokenModel.query.filter_by(player_id=player.id).delete()
    return _new_session(player)


# ── Email: confirming an address, resetting a password ──────────────────────

EMAIL_MAX = 254
CONFIRM_HOURS = 48
RESET_MINUTES = 60
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _hash(code):
    return hashlib.sha256(code.encode()).hexdigest()


def _new_link_code(player, purpose, minutes, email=None):
    """A new code (the older ones of the same purpose stop working)."""
    EmailTokenModel.query.filter_by(player_id=player.id, purpose=purpose).delete()
    code = secrets.token_urlsafe(32)
    db.session.add(EmailTokenModel(token_hash=_hash(code), player_id=player.id, purpose=purpose, email=email,
                                   expires_at=_now() + timedelta(minutes=minutes)))
    return code


def _use_link_code(code, purpose):
    """The token row of a code (deleted: it works once), or AccountError."""
    row = db.session.get(EmailTokenModel, _hash(code or ""))
    if row is None or row.purpose != purpose:
        raise AccountError("This link doesn't work (any more)")
    db.session.delete(row)
    expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
    if expires < _now():
        db.session.commit()
        raise AccountError("This link has expired: ask for a new one")
    return row


def _email_owner(email):
    return PlayerModel.query.filter_by(email_key=email.strip().casefold()).first()


def ask_to_confirm_email_check(email):
    """Would this address do for a new account? AccountError if not."""
    email = (email or "").strip()
    if len(email) > EMAIL_MAX or not _EMAIL.match(email):
        raise AccountError("That doesn't look like an email address")
    if _email_owner(email) is not None:
        raise AccountError("That email belongs to another account")


def ask_to_confirm_email(player, email, password=None):
    """An account gives an email address: returns the code of the link that
    confirms it (it is the account's once confirmed). With a password: it must
    be right (an address decides who can reset the password)."""
    if not player.is_account:
        raise AccountError("Guests have no password: create an account")
    if password is not None and player.password_hash is not None and not check_password_hash(player.password_hash, password):
        raise WrongPassword("Wrong password")
    email = (email or "").strip()
    if len(email) > EMAIL_MAX or not _EMAIL.match(email):
        raise AccountError("That doesn't look like an email address")
    owner = _email_owner(email)
    if owner is not None and owner.id != player.id:
        raise AccountError("That email belongs to another account")
    code = _new_link_code(player, "confirm", CONFIRM_HOURS * 60, email=email)
    db.session.commit()
    return email, code


def confirm_email(code):
    """The link in the confirmation email: the address becomes the account's."""
    row = _use_link_code(code, "confirm")
    owner = _email_owner(row.email)
    if owner is not None and owner.id != row.player_id:
        db.session.commit()
        raise AccountError("That email belongs to another account")
    player = db.session.get(PlayerModel, row.player_id)
    player.email, player.email_key = row.email, row.email.casefold()
    _commit_or("That email belongs to another account")
    return player


def ask_to_reset(name_or_email, may_send=lambda email: True):
    """Forgot the password: (player, code) for the account with this name or
    confirmed email, or (None, None). The caller emails the link. may_send:
    asked first, so that a refused request leaves the last link working."""
    text = (name_or_email or "").strip()
    player = (_email_owner(text) if "@" in text else None) or account_by_name(text)   # (a name may have an @)
    if player is None or not player.is_account or not player.email or not may_send(player.email):
        return None, None
    code = _new_link_code(player, "reset", RESET_MINUTES)
    db.session.commit()
    return player, code


def reset_password(code, password):
    """The link in the reset email: a new password. Every device is logged
    out (someone else may have been in); this browser is logged in.
    Returns (player, session token)."""
    if not PASSWORD_MIN <= len(password or "") <= PASSWORD_MAX:
        raise AccountError(f"Password: at least {PASSWORD_MIN} characters")
    row = _use_link_code(code, "reset")
    player = db.session.get(PlayerModel, row.player_id)
    token = _set_password(player, password)
    db.session.commit()
    return player, token


def _free_name(wanted):
    """An account name from a Google name: the name itself, or with a
    number added ("Dana 2") when an account has it already."""
    base = names.clean(str(wanted or ""))[:NAME_MAX].strip() or "Player"
    while len(name_key(base)) > NAME_KEY_MAX - 5:        # (room for a number)
        base = base[:-1]
    name, n = base, 1
    while account_by_name(name) is not None:
        n += 1
        name = f"{base[:NAME_MAX - len(str(n)) - 1].rstrip()} {n}"
    return name


GOOGLE_LINK_MINUTES = 10
RECENT_LOGIN_MINUTES = 15


def ask_to_connect_google(player, password):
    """The profile's "Connect Google": the account's password, then a code
    for /auth/google/start (?link=), so only its owner connects a Google
    account to it (whoever has the Google account could log in to it)."""
    if not player.is_account:
        raise AccountError("Guests have no password: create an account")
    if player.google_id is not None:
        raise AccountError("Google is connected already")
    if player.password_hash is not None and not check_password_hash(player.password_hash, password or ""):
        raise WrongPassword("Wrong password")
    code = _new_link_code(player, "google", GOOGLE_LINK_MINUTES)
    db.session.commit()
    return code


def recent_login(token, minutes=RECENT_LOGIN_MINUTES):
    """Was this browser logged in within the last minutes? (An account with
    no password proves it is its owner by logging in with Google again.)"""
    session = db.session.get(SessionModel, token) if token else None
    if session is None or session.created_at is None:
        return False
    created = session.created_at if session.created_at.tzinfo else session.created_at.replace(tzinfo=timezone.utc)
    return created >= _now() - timedelta(minutes=minutes)


def google_login(claims, token=None, link=None):
    """Log in with a Google account (claims: its identity, lib/google_login.py):
    - with `link` (a code from ask_to_connect_google): Google is connected to
      that account, which must be the one logged in in this browser;
    - the account already connected to it;
    - else the account whose confirmed email is the Google account's, if
      Google is its owner (lib/google_login.owns_email): it is connected now;
    - else a new account, named after the Google name; if this browser plays
      as a guest, that guest becomes it (its games and statistics stay).
    The account gets the Google email if it has none. This browser always
    gets a new session (lib: recent_login). Returns (player, token)."""
    sub = str(claims["sub"])
    email = verified_email(claims)
    current = player_by_token(token)
    player = PlayerModel.query.filter_by(google_id=sub).first()
    if link is not None:
        row = _use_link_code(link, "google")
        if current is None or row.player_id != current.id:
            db.session.commit()
            raise AccountError("Google login didn't work: try again")
        if player is not None and player is not current:
            db.session.commit()
            raise AccountError("That Google account is connected to another account")
        player = current
    if player is None and email and owns_email(claims):
        player = _email_owner(email)
        if player is not None and player.google_id is not None:     # (connected to another Google account)
            player = None
    if player is None:
        name = _free_name(claims.get("name") or claims.get("given_name") or (email or "").split("@")[0])
        if current is not None and not current.is_account:
            player = current
        else:
            player = PlayerModel(id=str(uuid.uuid4()))
            db.session.add(player)
        player.name, player.name_key = name, name_key(name)
    player.google_id = sub
    if email and not player.email and _email_owner(email) is None:
        player.email, player.email_key = email, email.casefold()
    session = db.session.get(SessionModel, token) if token else None
    if session is not None:                   # (a new one: the login is recent)
        db.session.delete(session)
    token = _new_session(player)
    _commit_or("Google login didn't work: try again")
    return player, token


def logout_player(token):
    """Forget this browser's session (the player, other devices and games stay)."""
    session = db.session.get(SessionModel, token) if token else None
    if session:
        db.session.delete(session)
        db.session.commit()


# ── Writing games ────────────────────────────────────────────────────────────

def _lobby_fields(game):
    return {k: v for k, v in game.items() if k not in ("game_state", "seq")}


def _update_summary(record, state):
    record.status = state["status"]
    record.result = state.get("result")
    record.turn_number = state.get("turn_number")
    record.summary_players = [{"name": p["name"], "role": p["role"]} for p in state["players"]]


def start_game_record(game, inputs, event="start_game"):
    """Create the record of a new game: event 0 = the setup inputs + a snapshot."""
    state = game["game_state"]
    known = [p["id"] for p in state["players"] if db.session.get(PlayerModel, p["id"])]
    record = GameRecordModel(lobby_id=game["lobby_id"], name=game.get("name"),
                             lobby=copy.deepcopy(_lobby_fields(game)), last_seq=0,
                             members=[GameMemberModel(player_id=pid) for pid in known])
    _update_summary(record, state)
    db.session.add(record)
    db.session.add(GameEventModel(game_id=record.lobby_id, seq=0, event=event, data=inputs,
                                  changes=None, state_hash=state_hash(state),
                                  snapshot=copy.deepcopy(state)))
    db.session.commit()


def add_game_event(game, seq, event, player_id, data, changes, snapshot=False):
    """Append one change. snapshot=True also stores the full state."""
    state = game["game_state"]
    record = db.session.get(GameRecordModel, game["lobby_id"])
    if record is None:
        raise LookupError(f"no record for game {game['lobby_id']}")
    db.session.add(GameEventModel(game_id=record.lobby_id, seq=seq, event=event,
                                  player_id=player_id, data=data, changes=changes,
                                  state_hash=state_hash(state),
                                  snapshot=copy.deepcopy(state) if snapshot else None))
    record.last_seq = seq
    _update_summary(record, state)
    db.session.commit()


# ── Reading games ────────────────────────────────────────────────────────────

def rebuild_game(record):
    """The game dict at its last event: latest snapshot + the recorded changes
    after it. Uses only stored data, never the rules code."""
    last_snapshot = (record.events.filter(GameEventModel.snapshot.isnot(None))
                     .order_by(None).order_by(GameEventModel.seq.desc()).first())
    if last_snapshot is None:
        raise LookupError(f"game {record.lobby_id} has no snapshot")
    state = last_snapshot.snapshot
    seq = last_snapshot.seq
    expected_hash = last_snapshot.state_hash
    for ev in record.events.filter(GameEventModel.seq > last_snapshot.seq):
        if ev.seq != seq + 1:
            raise LookupError(f"game {record.lobby_id}: event #{seq + 1} is missing")
        state = apply_patch(state, ev.changes or [])
        seq, expected_hash = ev.seq, ev.state_hash
    if not isinstance(state, dict) or (expected_hash and state_hash(state) != expected_hash):
        raise LookupError(f"game {record.lobby_id}: rebuilt state does not match its checksum at #{seq}")
    return {**copy.deepcopy(record.lobby), "game_state": copy.deepcopy(state), "seq": seq}


def game_history(record):
    """Every event of a game with the state after it, oldest first:
    yields (event row, state). Starts from the setup snapshot and applies the
    recorded changes (it never needs the rules code). Raises LookupError if
    the history is broken."""
    state = None
    seq = None
    for ev in record.events:
        if ev.snapshot is not None and state is None:
            state = copy.deepcopy(ev.snapshot)
        elif state is None:
            raise LookupError(f"game {record.lobby_id}: event #{ev.seq} comes before any snapshot")
        elif ev.seq != seq + 1:
            raise LookupError(f"game {record.lobby_id}: event #{seq + 1} is missing")
        else:
            state = apply_patch(state, ev.changes or [])
        seq = ev.seq
        if ev.state_hash and state_hash(state) != ev.state_hash:
            raise LookupError(f"game {record.lobby_id}: the state after #{seq} does not match its checksum")
        yield ev, state


def share_game(record):
    """The game's share token, made on first use (finished games only)."""
    if record.status == "playing":
        raise ValueError("only finished games can be shared")
    if not record.share_token:
        record.share_token = secrets.token_urlsafe(16)
        db.session.commit()
    return record.share_token


def unshare_game(record):
    record.share_token = None
    db.session.commit()


def game_by_share_token(token):
    if not token:
        return None
    record = GameRecordModel.query.filter_by(share_token=token).first()
    return record if record is not None and record.status != "playing" else None


def add_member(game_id, player_id):
    """Someone took over a seat: the game is theirs too (their list, replays)."""
    if db.session.get(PlayerModel, player_id) and not is_member(game_id, player_id):
        db.session.add(GameMemberModel(game_id=game_id, player_id=player_id))
        if db.session.get(GameStatsModel, game_id) is not None:
            db.session.flush()
            _copy_members(game_id)
        db.session.commit()


def is_member(game_id, player_id):
    return db.session.get(GameMemberModel, (game_id, player_id)) is not None


def save_game_stats(record):
    """Work out and store the statistics of a finished game (again, if they
    are already there). Returns the stats dict."""
    from lib.game_stats import compute_stats
    stats = compute_stats(record.lobby, game_history(record))
    row = db.session.get(GameStatsModel, record.lobby_id) or GameStatsModel(lobby_id=record.lobby_id)
    row.status = stats["status"]
    row.score = stats["score"]
    row.difficulty = stats["difficulty"]
    row.player_count = len(stats["players"])
    row.turns = stats["turns"]
    row.outbreaks = stats["outbreaks"]
    row.duration_seconds = stats["duration_seconds"]
    row.finished_at = datetime.fromisoformat(stats["ended_at"]) if stats["ended_at"] else None
    row.stats = stats
    row.name = record.name
    row.private = bool((record.lobby or {}).get("private"))
    _copy_settings(row, record)
    db.session.add(row)
    db.session.flush()
    _copy_members(record.lobby_id)
    db.session.commit()
    return stats


def _copy_settings(row, record):
    for name in STATS_SETTINGS:
        setattr(row, name, bool((record.lobby or {}).get(name)))


def _copy_members(game_id):
    """The game's players, to its statistics (they outlive the record)."""
    have = {m.player_id for m in StatsMemberModel.query.filter_by(game_id=game_id)}
    for m in GameMemberModel.query.filter_by(game_id=game_id):
        if m.player_id not in have:
            db.session.add(StatsMemberModel(game_id=game_id, player_id=m.player_id))


def game_stats(game_id):
    """The stored statistics of a finished game, or None."""
    row = db.session.get(GameStatsModel, game_id)
    return row.stats if row is not None else None


def backfill_game_stats():
    """Stats for finished games that have none (games that ended before
    statistics existed), or older ones without the players' ids (profiles
    need them). Returns how many were added or redone."""
    from lib.game_stats import SCORE_VERSION, rescore
    have = set()
    for row in GameStatsModel.query.all():
        if not all("id" in seat for seat in row.stats.get("players", [])):
            continue
        have.add(row.lobby_id)
        if row.multi_role is None:                               # saved before the settings were
            record = db.session.get(GameRecordModel, row.lobby_id)
            if record is not None:
                _copy_settings(row, record)
            else:                                                # an old game: what its team tells
                roles = [seat["role"] for seat in row.stats["players"]]
                row.multi_role, row.unlimited_undo = len(set(roles)) < len(roles), False
        if row.stats.get("score_version") != SCORE_VERSION:      # scored with an older formula
            row.stats = rescore(dict(row.stats))
            row.score = row.stats["score"]
    db.session.commit()
    added = 0
    for record in GameRecordModel.query.filter(GameRecordModel.status != "playing").all():
        if record.lobby_id in have:
            continue
        try:
            save_game_stats(record)
            added += 1
        except (LookupError, ValueError, KeyError) as e:
            db.session.rollback()
            print(f"[db] no statistics for game {record.lobby_id}: {e}")
    return added


# ── High scores and profiles ─────────────────────────────────────────────────

def _team(stats):
    return [{"id": seat.get("id"), "name": seat["name"], "role": seat["role"]} for seat in stats["players"]]


def _played_in(game_id, player_id):
    return player_id is not None and db.session.get(StatsMemberModel, (game_id, player_id)) is not None


def _game_row(stats_row, viewer_id=None):
    """A finished game in a list: what the high scores and profiles show.
    A private room's name and id only for its own players; the replay while the
    game's record is kept (cleanup_old_games) and the viewer may watch it."""
    record = db.session.get(GameRecordModel, stats_row.lobby_id)
    own = _played_in(stats_row.lobby_id, viewer_id)
    return {
        "lobby_id": stats_row.lobby_id if (own or not stats_row.private) else None,      # (a key to the game)
        "name": stats_row.name if (own or not stats_row.private) else None,
        "private": stats_row.private,
        "status": stats_row.status,
        "score": stats_row.score,
        "difficulty": stats_row.difficulty,
        "player_count": stats_row.player_count,
        **{name: getattr(stats_row, name) for name in STATS_SETTINGS},
        "turns": stats_row.turns,
        "outbreaks": stats_row.outbreaks,
        "duration_seconds": stats_row.duration_seconds,
        "finished_at": stats_row.finished_at.isoformat() if stats_row.finished_at else None,
        "team": _team(stats_row.stats),
        "replay": record is not None and viewer_id is not None and can_watch(record, viewer_id),
    }


def update_lobby(lobby_id, **settings):
    """Change lobby fields of a started game's record (they survive a restart)."""
    record = db.session.get(GameRecordModel, lobby_id)
    if record is not None:
        record.lobby = {**record.lobby, **settings}
        db.session.commit()


def may_see_stats(game_id, player_id):
    """A private game's statistics are its players' only."""
    stats_row = db.session.get(GameStatsModel, game_id)
    if stats_row is not None:
        return not stats_row.private or _played_in(game_id, player_id) or is_member(game_id, player_id)
    record = db.session.get(GameRecordModel, game_id)
    return record is not None and can_watch(record, player_id)


def can_watch(record, player_id):
    """May this player watch the game's replay? Its players may; anyone
    logged in may once it is over, unless the room was private."""
    if is_member(record.lobby_id, player_id):
        return True
    return record.status != "playing" and not (record.lobby or {}).get("private")


def high_scores(difficulty=None, player_count=None, limit=20, viewer_id=None, bracket="classic"):
    """The best won games of a bracket: highest score first, the earlier on a tie."""
    q = GameStatsModel.query.filter(GameStatsModel.status == "won", GameStatsModel.score.isnot(None),
                                    *BRACKETS[bracket]())
    if difficulty:
        q = q.filter(GameStatsModel.difficulty == difficulty)
    if player_count:
        q = q.filter(GameStatsModel.player_count == player_count)
    rows = q.order_by(GameStatsModel.score.desc(), GameStatsModel.finished_at.asc()).limit(limit).all()
    return [{**_game_row(row, viewer_id), "rank": rank} for rank, row in enumerate(rows, start=1)]


def player_profile(player_id, viewer_id=None, recent=20):
    """A player's record: finished games, wins, their usual role, best score
    (not with unlimited undo: see BRACKETS),
    totals of what they did, and their latest games. None if no such player."""
    player = db.session.get(PlayerModel, player_id)
    if player is None:
        return None
    rows = (GameStatsModel.query
            .join(StatsMemberModel, StatsMemberModel.game_id == GameStatsModel.lobby_id)
            .filter(StatsMemberModel.player_id == player_id)
            .order_by(GameStatsModel.finished_at.desc()).all())
    totals = {k: 0 for k in ("actions", "moves", "cubes_removed", "cards_shared", "cures",
                             "events_played", "stations_built")}
    roles, by_difficulty, games = {}, {}, []
    best = None
    for stats_row in rows:
        seat = next((s for s in stats_row.stats["players"] if s.get("id") == player_id), None)
        if seat:
            roles[seat["role"]] = roles.get(seat["role"], 0) + 1
            for k in totals:
                totals[k] += seat.get(k, 0)
        d = by_difficulty.setdefault(str(stats_row.difficulty), {"played": 0, "won": 0})
        d["played"] += 1
        d["won"] += stats_row.status == "won"
        if stats_row.score is not None and not stats_row.unlimited_undo and (best is None or stats_row.score > best["score"]):
            best = {"score": stats_row.score, "lobby_id": _game_row(stats_row, viewer_id)["lobby_id"]}
        if len(games) < recent:
            games.append({**_game_row(stats_row, viewer_id), "role": seat["role"] if seat else None})
    wins = sum(1 for s in rows if s.status == "won")
    playing = (GameRecordModel.query.join(GameMemberModel)
               .filter(GameMemberModel.player_id == player_id, GameRecordModel.status == "playing").count())
    return {
        "id": player.id,
        "name": player.name,
        "account": player.is_account,
        "since": player.created_at.isoformat() if player.created_at else None,
        "played": len(rows),
        "won": wins,
        "lost": len(rows) - wins,
        "playing": playing,
        "best": best,
        "roles": sorted(([r, n] for r, n in roles.items()), key=lambda x: -x[1]),
        "by_difficulty": by_difficulty,
        "totals": totals,
        "games": games,
    }


# ── Old games ────────────────────────────────────────────────────────────────

KEEP_FINISHED_DAYS = int(os.environ.get("KEEP_FINISHED_DAYS", 365))       # after the game ended
KEEP_UNFINISHED_DAYS = int(os.environ.get("KEEP_UNFINISHED_DAYS", 730))   # after its last move


def _aware(moment):
    """SQLite gives back times without their zone: they are UTC."""
    return moment if moment is None or moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def cleanup_old_games(now=None, keep_finished_days=None, keep_unfinished_days=None):
    """Delete the records of old games: finished ones a year after they ended,
    unfinished ones after two years without a move (see KEEP_*_DAYS). Their
    moves, replays and share links go; the statistics and scores stay (a
    finished game without them gets them first, else it is kept).
    Returns the ids of the deleted games."""
    from datetime import timedelta
    now = now or _now()
    finished_before = now - timedelta(days=KEEP_FINISHED_DAYS if keep_finished_days is None else keep_finished_days)
    idle_before = now - timedelta(days=KEEP_UNFINISHED_DAYS if keep_unfinished_days is None else keep_unfinished_days)
    gone = []
    for record in GameRecordModel.query.all():
        if record.status == "playing":
            if _aware(record.updated_at) is None or _aware(record.updated_at) >= idle_before:
                continue
        else:
            stats_row = db.session.get(GameStatsModel, record.lobby_id)
            ended = _aware((stats_row and stats_row.finished_at) or record.updated_at)
            if ended is None or ended >= finished_before:
                continue
            if stats_row is None:
                try:
                    save_game_stats(record)
                except (LookupError, ValueError, KeyError) as e:
                    db.session.rollback()
                    print(f"[db] keeping old game {record.lobby_id}: no statistics ({e})")
                    continue
        GameEventModel.query.filter_by(game_id=record.lobby_id).delete()
        GameMemberModel.query.filter_by(game_id=record.lobby_id).delete()
        db.session.delete(record)
        gone.append(record.lobby_id)
    db.session.commit()
    return gone


def unfinished_games():
    games = []
    for record in GameRecordModel.query.filter_by(status="playing").all():
        try:
            games.append(rebuild_game(record))
        except LookupError as e:
            alerts.report("an unfinished game could not be restored", e)
    return games


def games_of_player(player_id):
    rows = (GameRecordModel.query.join(GameMemberModel)
            .filter(GameMemberModel.player_id == player_id)
            .order_by(GameRecordModel.updated_at.desc()).all())
    return [row.summary() for row in rows]


# ── Old data ─────────────────────────────────────────────────────────────────

def import_legacy_games():
    """Games saved by the earlier version (one JSON state per row in the `games`
    table) become event-sourced records starting with a snapshot. The old table
    is left untouched."""
    if "games" not in inspect(db.engine).get_table_names():
        return 0
    imported = 0
    rows = db.session.execute(text("SELECT lobby_id, data FROM games")).all()
    for lobby_id, data in rows:
        if db.session.get(GameRecordModel, lobby_id):
            continue
        game = json.loads(data) if isinstance(data, str) else data
        game = rename_game(game)              # names used then: see lib/schema.py
        state = game["game_state"]
        state.setdefault("seed", secrets.randbits(52))   # lets future epidemics be replayed
        state.setdefault("epidemics_drawn", state.get("infection_rate", 0))
        start_game_record(game, {"imported_from": "games"}, event="legacy_import")
        imported += 1
    return imported
