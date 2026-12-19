"""The room's settings with a finished game's statistics, so the high scores can
have a list for each: multi_role, unlimited_undo, tutorial. Empty = not known;
db.backfill_game_stats fills them in from the game records still kept.

Revision ID: 0009_stats_settings
Revises: 0008_google
Create Date: 2026-12-19
"""
import sqlalchemy as sa
from alembic import op

revision = "0009_stats_settings"
down_revision = "0008_google"
branch_labels = None
depends_on = None

SETTINGS = ("multi_role", "unlimited_undo", "tutorial")


def upgrade():
    with op.batch_alter_table("game_stats") as batch:
        for name in SETTINGS:
            batch.add_column(sa.Column(name, sa.Boolean, nullable=True))


def downgrade():
    with op.batch_alter_table("game_stats") as batch:
        for name in SETTINGS:
            batch.drop_column(name)
