"""Tenant-scoped idempotency receipts for Studio project creation.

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
    op.add_column("studio_projects", sa.Column("creation_key", sa.String(128), nullable=True))
    op.add_column("studio_projects", sa.Column("creation_request_hash", sa.String(64), nullable=True))
    op.create_unique_constraint("uq_studio_projects_tenant_creation_key", "studio_projects", ["tenant_id", "creation_key"])


def downgrade() -> None:
    op.drop_constraint("uq_studio_projects_tenant_creation_key", "studio_projects", type_="unique")
    op.drop_column("studio_projects", "creation_request_hash")
    op.drop_column("studio_projects", "creation_key")
