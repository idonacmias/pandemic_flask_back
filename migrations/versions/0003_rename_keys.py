"""Rename misspelled keys in the stored data (see lib/schema.py):
infaction_cards / discard_infaction_cards / infaction_rate / outbreacks in
every game state, multy_role in every lobby.

Games are event sourced, so the renaming goes through every snapshot and every
patch (lib/event_store format), and every checksum is recomputed - but only
where the old checksum was right: an event that was already corrupt stays
detectably corrupt.

Revision ID: 0003_rename_keys
Revises: 0002_share_token
Create Date: 2026-12-16
"""
import sqlalchemy as sa
from alembic import op

from lib import schema
from lib.event_store import apply_patch, state_hash

revision = "0003_rename_keys"
down_revision = "0002_share_token"
branch_labels = None
depends_on = None

JSON = sa.JSON(none_as_null=True)       # None must stay SQL NULL (db.py does the same)
game_records = sa.table("game_records", sa.column("lobby_id", sa.String), sa.column("lobby", JSON))
waiting_lobbies = sa.table("waiting_lobbies", sa.column("lobby_id", sa.String), sa.column("data", JSON))
game_events = sa.table("game_events", sa.column("id", sa.Integer), sa.column("game_id", sa.String),
                       sa.column("seq", sa.Integer), sa.column("changes", JSON),
                       sa.column("snapshot", JSON), sa.column("state_hash", sa.String))


def _convert(state_keys, lobby_keys):
    conn = op.get_bind()

    for lobby_id, lobby in conn.execute(sa.select(game_records.c.lobby_id, game_records.c.lobby)).all():
        conn.execute(game_records.update().where(game_records.c.lobby_id == lobby_id)
                     .values(lobby=schema.rename_keys(lobby, lobby_keys)))
    for lobby_id, data in conn.execute(sa.select(waiting_lobbies.c.lobby_id, waiting_lobbies.c.data)).all():
        conn.execute(waiting_lobbies.update().where(waiting_lobbies.c.lobby_id == lobby_id)
                     .values(data=schema.rename_keys(data, lobby_keys)))

    game_ids = conn.execute(sa.select(game_events.c.game_id).distinct()).scalars().all()
    for game_id in game_ids:
        rows = conn.execute(sa.select(game_events.c.id, game_events.c.seq, game_events.c.changes,
                                      game_events.c.snapshot, game_events.c.state_hash)
                            .where(game_events.c.game_id == game_id).order_by(game_events.c.seq)).all()
        state, previous_seq = None, None           # the state after each event, old names
        for row_id, seq, changes, snapshot, old_hash in rows:
            gap = previous_seq is not None and seq != previous_seq + 1
            if state is None or gap:
                state = snapshot                    # (re)start where a full state is stored
            else:
                state = apply_patch(state, changes or [])
            previous_seq = seq

            new_hash = old_hash
            if state is not None and old_hash and state_hash(state) == old_hash:
                new_hash = state_hash(schema.rename_keys(state, state_keys))
            conn.execute(game_events.update().where(game_events.c.id == row_id).values(
                changes=schema.rename_patch(changes, state_keys),
                snapshot=schema.rename_keys(snapshot, state_keys) if snapshot is not None else None,
                state_hash=new_hash))


def upgrade():
    _convert(schema.STATE_KEYS, schema.LOBBY_KEYS)


def downgrade():
    _convert(schema.reverse(schema.STATE_KEYS), schema.reverse(schema.LOBBY_KEYS))
