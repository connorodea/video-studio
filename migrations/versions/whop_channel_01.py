"""Whop billing channel columns, webhook/membership idempotency tables, and OAuth PKCE state table.

Revision ID: whop_channel_01
Revises: signup_paywall_01
"""

import sqlalchemy as sa
from alembic import op

revision = "whop_channel_01"
down_revision = "signup_paywall_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("whop_user_id", sa.String(64), nullable=True))
    op.add_column("tenants", sa.Column("whop_membership_id", sa.String(128), nullable=True))
    op.add_column("tenants", sa.Column("whop_membership_event_ts", sa.BigInteger(), nullable=True))
    op.create_index("uq_tenants_whop_user_id", "tenants", ["whop_user_id"], unique=True)
    op.create_index("ix_tenants_whop_membership_id", "tenants", ["whop_membership_id"])

    op.add_column("users", sa.Column("whop_user_id", sa.String(64), nullable=True))
    op.create_index("uq_users_whop_user_id", "users", ["whop_user_id"], unique=True)

    op.create_table(
        "whop_events",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "whop_memberships",
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("last_event_ts", sa.BigInteger(), nullable=False),
        sa.Column("terminal", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )

    op.create_table(
        "oauth_states",
        sa.Column("state_hash", sa.String(64), primary_key=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("code_verifier", sa.Text(), nullable=False),
        sa.Column("nonce", sa.String(128), nullable=False),
        sa.Column("redirect_after", sa.String(512), nullable=True),
        sa.Column("mint_api_key", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("oauth_states")
    op.drop_table("whop_memberships")
    op.drop_table("whop_events")
    op.drop_index("uq_users_whop_user_id", table_name="users")
    op.drop_column("users", "whop_user_id")
    op.drop_index("ix_tenants_whop_membership_id", table_name="tenants")
    op.drop_index("uq_tenants_whop_user_id", table_name="tenants")
    op.drop_column("tenants", "whop_membership_event_ts")
    op.drop_column("tenants", "whop_membership_id")
    op.drop_column("tenants", "whop_user_id")
