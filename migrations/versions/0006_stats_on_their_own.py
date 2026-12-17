"""Statistics kept for good: game_stats no longer depends on game_records
(old game records are deleted after a while, their scores stay). It gets its
own copy of the room's name and privacy, and game_stats_members its players.

Revision ID: 0006_stats_on_their_own
Revises: 0005_accounts
Create Date: 2026-12-17
"""
import sqlalchemy as sa
from alembic import op

revision = "0006_stats_on_their_own"
down_revision = "0005_accounts"
branch_labels = None
depends_on = None

COLUMNS = ("lobby_id, status, score, difficulty, player_count, turns, outbreaks, "
           "duration_seconds, finished_at, stats")
INDEXES = ("status", "score", "difficulty", "finished_at")


def _stats_table(name, foreign_key):
    lobby_id = (sa.Column("lobby_id", sa.String(36), sa.ForeignKey("game_records.lobby_id"), primary_key=True)
                if foreign_key else sa.Column("lobby_id", sa.String(36), primary_key=True))
    extra = [] if foreign_key else [sa.Column("name", sa.String(80)),
                                    sa.Column("private", sa.Boolean, nullable=False, server_default=sa.false())]
    op.create_table(
        name, lobby_id, *extra,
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


def _swap(new, foreign_key, copy_sql):
    """Make the table again (SQLite can't drop a foreign key in place)."""
    _stats_table(new, foreign_key)
    op.execute(copy_sql)
    for column in INDEXES:
        op.drop_index(f"ix_game_stats_{column}", "game_stats")
    op.drop_table("game_stats")
    op.rename_table(new, "game_stats")
    for column in INDEXES:
        op.create_index(f"ix_game_stats_{column}", "game_stats", [column])


def upgrade():
    _swap("game_stats_new", False,
          f"INSERT INTO game_stats_new ({COLUMNS}, name, private) "
          f"SELECT s.lobby_id, s.status, s.score, s.difficulty, s.player_count, s.turns, s.outbreaks, "
          f"s.duration_seconds, s.finished_at, s.stats, r.name, "
          f"COALESCE(json_extract(r.lobby, '$.private') = 1, 0) "
          f"FROM game_stats s LEFT JOIN game_records r ON r.lobby_id = s.lobby_id"
          if op.get_bind().dialect.name == "sqlite" else
          f"INSERT INTO game_stats_new ({COLUMNS}, name, private) "
          f"SELECT s.lobby_id, s.status, s.score, s.difficulty, s.player_count, s.turns, s.outbreaks, "
          f"s.duration_seconds, s.finished_at, s.stats, r.name, "
          f"COALESCE((r.lobby::json ->> 'private')::boolean, false) "
          f"FROM game_stats s LEFT JOIN game_records r ON r.lobby_id = s.lobby_id")
    op.create_table(
        "game_stats_members",
        sa.Column("game_id", sa.String(36), sa.ForeignKey("game_stats.lobby_id"), primary_key=True),
        sa.Column("player_id", sa.String(36), sa.ForeignKey("players.id"), primary_key=True),
    )
    op.execute("INSERT INTO game_stats_members (game_id, player_id) "
               "SELECT m.game_id, m.player_id FROM game_members m "
               "JOIN game_stats s ON s.lobby_id = m.game_id")


def downgrade():
    op.drop_table("game_stats_members")
    # statistics whose game record is gone can't go back under the foreign key
    _swap("game_stats_old", True,
          f"INSERT INTO game_stats_old ({COLUMNS}) SELECT {COLUMNS} FROM game_stats "
          f"WHERE lobby_id IN (SELECT lobby_id FROM game_records)")
