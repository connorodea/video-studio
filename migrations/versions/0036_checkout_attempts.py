"""Durable subscription checkout attempts.

Revision ID: 0036
Revises: 0035
"""

import sqlalchemy as sa
from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "checkout_attempts",
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("attempt_id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.String(64), nullable=False),
        sa.Column("plan", sa.String(32), nullable=False),
        sa.Column("price_id", sa.String(255), nullable=False),
        sa.Column("success_url", sa.Text(), nullable=False),
        sa.Column("cancel_url", sa.Text(), nullable=False),
        sa.Column("session_id", sa.String(255)),
        sa.Column("created_at_s", sa.BigInteger(), nullable=False),
        sa.Column("retired_at_s", sa.BigInteger()),
    )
    op.create_index(
        "uq_checkout_attempts_active_tenant",
        "checkout_attempts",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("retired_at_s IS NULL"),
        sqlite_where=sa.text("retired_at_s IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_checkout_attempts_active_tenant", table_name="checkout_attempts")
    op.drop_table("checkout_attempts")
