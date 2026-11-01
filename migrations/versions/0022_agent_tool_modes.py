"""agent: per-tool permission modes, and runs that wait for the user's answer

Revision ID: 0022
Revises: 0021
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_conversations", sa.Column("tool_modes", sa.JSON(), server_default="{}", nullable=False))
    op.add_column("agent_conversations", sa.Column("approved_tools", sa.JSON(), server_default="[]", nullable=False))
    op.add_column("agent_runs", sa.Column("pending", sa.JSON(), nullable=True))
    op.add_column("agent_runs", sa.Column("resumed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_runs", "resumed_at")
    op.drop_column("agent_runs", "pending")
    op.drop_column("agent_conversations", "approved_tools")
    op.drop_column("agent_conversations", "tool_modes")
