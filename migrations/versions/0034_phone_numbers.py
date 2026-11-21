"""phone_numbers, inbound_sms: numbers that receive SMS codes, bound to a tenant and a channel label

Revision ID: 0034
Revises: 0033
"""

import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)


def _tenant() -> sa.Column:
    return sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "phone_numbers",
        sa.Column("phone_number", sa.String(16), nullable=False),
        _tenant(),
        sa.Column("channel_label", sa.String(100), nullable=False),
        sa.Column("provider_number_id", sa.String(64), nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("phone_number"),
    )
    op.create_index("ix_phone_numbers_tenant_id", "phone_numbers", ["tenant_id"])
    op.create_table(
        "inbound_sms",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("provider_message_id", sa.String(64), nullable=False),
        _tenant(),
        sa.Column(
            "phone_number",
            sa.String(16),
            sa.ForeignKey("phone_numbers.phone_number", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sender", sa.String(32), nullable=False),
        sa.Column("text_sealed", sa.Text(), nullable=False),
        sa.Column("received_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider_message_id", name="uq_inbound_sms_provider_message_id"),
    )
    op.create_index("ix_inbound_sms_tenant_id", "inbound_sms", ["tenant_id"])
    op.create_index("ix_inbound_sms_phone_number", "inbound_sms", ["phone_number"])


def downgrade() -> None:
    op.drop_table("inbound_sms")
    op.drop_table("phone_numbers")
