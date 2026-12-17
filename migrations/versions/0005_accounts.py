"""Accounts: a player may have a password (then their name is theirs alone),
and logins move to their own table, so one player can be logged in on
several devices.

  players.name_key        the name, lower-cased, for accounts only (unique)
  players.password_hash   None for guests
  sessions                one row per logged-in browser (was players.session_token)

Revision ID: 0005_accounts
Revises: 0004_game_stats
Create Date: 2026-12-17
"""
import secrets

import sqlalchemy as sa
from alembic import op

revision = "0005_accounts"
down_revision = "0004_game_stats"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "sessions",
        sa.Column("token", sa.String(64), primary_key=True),
        sa.Column("player_id", sa.String(36), sa.ForeignKey("players.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("last_seen", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_sessions_player_id", "sessions", ["player_id"])
    # everyone who is logged in stays logged in
    op.execute("INSERT INTO sessions (token, player_id, created_at, last_seen) "
               "SELECT session_token, id, created_at, last_seen FROM players")
    with op.batch_alter_table("players") as batch:
        batch.drop_index("ix_players_session_token")
        batch.drop_column("session_token")
        batch.add_column(sa.Column("name_key", sa.String(80), nullable=True))
        batch.add_column(sa.Column("password_hash", sa.String(255), nullable=True))
        batch.create_index("ix_players_name_key", ["name_key"], unique=True)


def downgrade():
    with op.batch_alter_table("players") as batch:
        batch.drop_index("ix_players_name_key")
        batch.drop_column("password_hash")
        batch.drop_column("name_key")
        batch.add_column(sa.Column("session_token", sa.String(64), nullable=True))
    connection = op.get_bind()
    tokens = dict(connection.execute(sa.text(
        "SELECT player_id, MAX(token) FROM sessions GROUP BY player_id")).fetchall())
    for (player_id,) in connection.execute(sa.text("SELECT id FROM players")).fetchall():
        connection.execute(sa.text("UPDATE players SET session_token = :t WHERE id = :id"),
                           {"t": tokens.get(player_id) or secrets.token_urlsafe(32), "id": player_id})
    with op.batch_alter_table("players") as batch:
        batch.alter_column("session_token", existing_type=sa.String(64), nullable=False)
        batch.create_index("ix_players_session_token", ["session_token"], unique=True)
    op.drop_index("ix_sessions_player_id", "sessions")
    op.drop_table("sessions")
