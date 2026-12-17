"""Statistics of finished games: game_stats (filled at the end of each game,
and for games that ended before, at the next server start).

Revision ID: 0004_game_stats
Revises: 0003_rename_keys
Create Date: 2026-12-17
"""
import sqlalchemy as sa
from alembic import op

revision = "0004_game_stats"
down_revision = "0003_rename_keys"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "game_stats",
        sa.Column("lobby_id", sa.String(36), sa.ForeignKey("game_records.lobby_id"), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("score", sa.Integer, nullable=True),
        sa.Column("difficulty", sa.Integer, nullable=True),
        sa.Column("player_count", sa.Integer, nullable=True),
        sa.Column("turns", sa.Integer, nullable=True),
        sa.Column("outbreaks", sa.Integer, nullable=True),
        sa.Column("duration_seconds", sa.Integer, nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stats", sa.JSON, nullable=False),
    )
    op.create_index("ix_game_stats_status", "game_stats", ["status"])
    op.create_index("ix_game_stats_score", "game_stats", ["score"])
    op.create_index("ix_game_stats_difficulty", "game_stats", ["difficulty"])
    op.create_index("ix_game_stats_finished_at", "game_stats", ["finished_at"])


def downgrade():
    op.drop_table("game_stats")
