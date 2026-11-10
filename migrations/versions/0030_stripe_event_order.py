"""billing: apply Stripe webhook events once and in order

Revision ID: 0028
Revises: resolve_attempts_01

0026 and 0027 are used by open branches (agent events, presets, studio, agent outcomes); this
revision skips them so the numbers do not collide. It chains after main's current head
(resolve_attempts_01, itself off 0025), so alembic keeps exactly one head. Any later migration
must chain after 0028 or re-point its down_revision the same way.
"""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "resolve_attempts_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("stripe_subscription_id", sa.String(255), nullable=True))
    op.add_column("tenants", sa.Column("plan_event_created", sa.BigInteger(), nullable=True))
    op.create_table(
        "stripe_events",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("stripe_events")
    op.drop_column("tenants", "plan_event_created")
    op.drop_column("tenants", "stripe_subscription_id")
