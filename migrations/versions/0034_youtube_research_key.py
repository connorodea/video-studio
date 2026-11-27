"""Add a tenant-owned YouTube Data API key.

Revision ID: 0034
Revises: 0033
"""

import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("youtube_data_api_key_sealed", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("tenants", "youtube_data_api_key_sealed")
