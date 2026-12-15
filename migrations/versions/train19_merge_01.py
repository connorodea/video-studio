"""Merge train-19 branch heads into a single Alembic head.

Revision ID: train19_merge_01
Revises: film_manifest_01, unit_economics_01
"""

revision = "train19_merge_01"
down_revision = ("film_manifest_01", "unit_economics_01")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
