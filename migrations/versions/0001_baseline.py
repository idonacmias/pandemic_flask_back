"""Baseline: the tables as they were before migrations were used.

Databases made before this had their tables created by db.create_all(), some
with fewer tables than others (waiting_lobbies came last). So every table is
created only if it is missing: the same migration brings an empty database and
any older one to the same schema. The old `games` table (from the first
version, imported by db.import_legacy_games) is left alone.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-16
"""
import sqlalchemy as sa
from alembic import op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def _missing(name):
    return name not in sa.inspect(op.get_bind()).get_table_names()


def upgrade():
    if _missing("players"):
        op.create_table(
            "players",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("name", sa.String(80), nullable=False),
            sa.Column("session_token", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True)),
            sa.Column("last_seen", sa.DateTime(timezone=True)),
        )
        op.create_index("ix_players_session_token", "players", ["session_token"], unique=True)

    if _missing("game_records"):
        op.create_table(
            "game_records",
            sa.Column("lobby_id", sa.String(36), primary_key=True),
            sa.Column("name", sa.String(80)),
            sa.Column("lobby", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(16)),
            sa.Column("result", sa.String(200)),
            sa.Column("turn_number", sa.Integer()),
            sa.Column("summary_players", sa.JSON()),
            sa.Column("last_seq", sa.Integer()),
            sa.Column("created_at", sa.DateTime(timezone=True)),
            sa.Column("updated_at", sa.DateTime(timezone=True)),
        )
        op.create_index("ix_game_records_status", "game_records", ["status"])

    if _missing("game_events"):
        op.create_table(
            "game_events",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("game_id", sa.String(36), sa.ForeignKey("game_records.lobby_id"), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("event", sa.String(40), nullable=False),
            sa.Column("player_id", sa.String(36)),
            sa.Column("data", sa.JSON()),
            sa.Column("changes", sa.JSON()),
            sa.Column("state_hash", sa.String(64)),
            sa.Column("snapshot", sa.JSON()),
            sa.Column("created_at", sa.DateTime(timezone=True)),
            sa.UniqueConstraint("game_id", "seq"),
        )
        op.create_index("ix_game_events_game_id", "game_events", ["game_id"])

    if _missing("game_members"):
        op.create_table(
            "game_members",
            sa.Column("game_id", sa.String(36), sa.ForeignKey("game_records.lobby_id"), primary_key=True),
            sa.Column("player_id", sa.String(36), sa.ForeignKey("players.id"), primary_key=True),
        )

    if _missing("waiting_lobbies"):
        op.create_table(
            "waiting_lobbies",
            sa.Column("lobby_id", sa.String(36), primary_key=True),
            sa.Column("data", sa.JSON(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True)),
        )


def downgrade():
    for table in ("waiting_lobbies", "game_members", "game_events", "game_records", "players"):
        op.drop_table(table)
