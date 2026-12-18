"""Log in with Google: players.google_id, the Google account ("sub") an
account logs in with (unique). Such an account may have no password.

Revision ID: 0008_google
Revises: 0007_email
Create Date: 2026-12-18
"""
import sqlalchemy as sa
from alembic import op

revision = "0008_google"
down_revision = "0007_email"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("players") as batch:
        batch.add_column(sa.Column("google_id", sa.String(255), nullable=True))
        batch.create_index("ix_players_google_id", ["google_id"], unique=True)


def downgrade():
    with op.batch_alter_table("players") as batch:
        batch.drop_index("ix_players_google_id")
        batch.drop_column("google_id")
