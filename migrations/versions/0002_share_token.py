"""Share links for finished games: game_records.share_token.

Revision ID: 0002_share_token
Revises: 0001_baseline
Create Date: 2026-12-16
"""
import sqlalchemy as sa
from alembic import op

revision = "0002_share_token"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("game_records") as batch:
        batch.add_column(sa.Column("share_token", sa.String(43), nullable=True))
        batch.create_index("ix_game_records_share_token", ["share_token"], unique=True)


def downgrade():
    with op.batch_alter_table("game_records") as batch:
        batch.drop_index("ix_game_records_share_token")
        batch.drop_column("share_token")
