"""Persist client retry aliases for checkout attempts.

Revision ID: 0037
Revises: 0036
"""

import sqlalchemy as sa
from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "checkout_attempt_aliases",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "attempt_id"],
            ["checkout_attempts.tenant_id", "checkout_attempts.attempt_id"],
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_checkout_attempt_aliases_attempt", "checkout_attempt_aliases", ["tenant_id", "attempt_id"])


def downgrade() -> None:
    op.drop_index("ix_checkout_attempt_aliases_attempt", table_name="checkout_attempt_aliases")
    op.drop_table("checkout_attempt_aliases")
