"""Email for accounts (password reset): players.email (confirmed address)
and email_key (lower-cased, unique); email_tokens, the links sent by email
(only a hash of their code is kept).

Revision ID: 0007_email
Revises: 0006_stats_on_their_own
Create Date: 2026-12-18
"""
import sqlalchemy as sa
from alembic import op

revision = "0007_email"
down_revision = "0006_stats_on_their_own"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("players") as batch:
        batch.add_column(sa.Column("email", sa.String(254), nullable=True))
        batch.add_column(sa.Column("email_key", sa.String(254), nullable=True))
        batch.create_index("ix_players_email_key", ["email_key"], unique=True)
    op.create_table(
        "email_tokens",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("player_id", sa.String(36), sa.ForeignKey("players.id"), nullable=False),
        sa.Column("purpose", sa.String(16), nullable=False),
        sa.Column("email", sa.String(254), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_email_tokens_player_id", "email_tokens", ["player_id"])


def downgrade():
    op.drop_index("ix_email_tokens_player_id", "email_tokens")
    op.drop_table("email_tokens")
    with op.batch_alter_table("players") as batch:
        batch.drop_index("ix_players_email_key")
        batch.drop_column("email_key")
        batch.drop_column("email")
