"""billing: apply Stripe webhook events once and in order

Revision ID: 0030
Revises: 0029

Chains after origin/main's head (0029, studio). 0026-0029 are taken on main by presets, agent
events, agent outcomes and studio, so this revision takes the next free number. Any later
migration must chain after 0030.
"""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("stripe_subscription_id", sa.String(255), nullable=True))
    op.add_column("tenants", sa.Column("stripe_subscription_created", sa.BigInteger(), nullable=True))
    op.add_column("tenants", sa.Column("plan_event_created", sa.BigInteger(), nullable=True))
    op.create_table(
        "stripe_events",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("stripe_events")
    op.drop_column("tenants", "plan_event_created")
    op.drop_column("tenants", "stripe_subscription_created")
    op.drop_column("tenants", "stripe_subscription_id")
