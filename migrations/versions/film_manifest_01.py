"""Film manifest tables: immutable versioned film state and locked reference assets (VS-15-009).

Revision ID: film_manifest_01
Revises: billing_plans_v2_01
"""

import sqlalchemy as sa
from alembic import op

revision = "film_manifest_01"
down_revision = "billing_plans_v2_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "film_reference_assets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reference_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("media_type", sa.String(128), nullable=False, server_default="application/octet-stream"),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("storage_uri", sa.Text(), nullable=True),
        sa.Column("rights_metadata", sa.JSON(), nullable=False),
        sa.Column("asset_metadata", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_film_reference_assets"),
        sa.UniqueConstraint("tenant_id", "reference_id", "version", name="uq_film_ref_assets_tenant_ref_ver"),
        sa.CheckConstraint("version >= 1", name="ck_film_reference_assets_version_positive"),
        sa.CheckConstraint(
            "category IN ('character_sheet', 'location', 'prop', 'wardrobe', 'anchor_frame')",
            name="ck_film_reference_assets_category_valid",
        ),
        sa.CheckConstraint("length(content_sha256) = 64", name="ck_film_reference_assets_sha256_len_64"),
        sa.CheckConstraint("size_bytes >= 0", name="ck_film_reference_assets_size_bytes_nonneg"),
    )
    op.create_index("ix_film_reference_assets_tenant_id", "film_reference_assets", ["tenant_id"])
    op.create_index("ix_film_ref_assets_tenant_cat", "film_reference_assets", ["tenant_id", "category"])
    op.create_index("ix_film_ref_assets_tenant_ref", "film_reference_assets", ["tenant_id", "reference_id"])

    op.create_table(
        "film_manifests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("latest_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("timeline_job_id", sa.Uuid(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("film_record_id", sa.Uuid(), sa.ForeignKey("films.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_film_manifests"),
        sa.CheckConstraint("latest_version >= 1", name="ck_film_manifests_latest_version_positive"),
    )
    op.create_index("ix_film_manifests_tenant_id", "film_manifests", ["tenant_id"])
    op.create_index("ix_film_manifests_timeline_job_id", "film_manifests", ["timeline_job_id"])
    op.create_index("ix_film_manifests_film_record_id", "film_manifests", ["film_record_id"])
    op.create_index("ix_film_manifests_tenant_updated", "film_manifests", ["tenant_id", "updated_at"])

    op.create_table(
        "film_manifest_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("film_id", sa.Uuid(), sa.ForeignKey("film_manifests.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("parent_version", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("brief_hash", sa.String(64), nullable=False),
        sa.Column("brief", sa.JSON(), nullable=True),
        sa.Column("format_version", sa.String(64), nullable=False),
        sa.Column("timeline_revision", sa.String(128), nullable=False),
        sa.Column("timeline_job_id", sa.Uuid(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("shot_plan", sa.JSON(), nullable=False),
        sa.Column("asset_references", sa.JSON(), nullable=False),
        sa.Column("pipeline_chain_ref", sa.JSON(), nullable=True),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("change_note", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_film_manifest_versions"),
        sa.UniqueConstraint("film_id", "version", name="uq_film_manifest_versions_film_ver"),
        sa.UniqueConstraint("tenant_id", "film_id", "version", name="uq_film_manifest_versions_tenant_film_ver"),
        sa.CheckConstraint("version >= 1", name="ck_film_manifest_versions_version_positive"),
        sa.CheckConstraint(
            "parent_version IS NULL OR parent_version < version",
            name="ck_film_manifest_versions_parent_lt_version",
        ),
        sa.CheckConstraint("length(brief_hash) = 64", name="ck_film_manifest_versions_brief_hash_len_64"),
        sa.CheckConstraint(
            "length(manifest_sha256) = 64",
            name="ck_film_manifest_versions_manifest_sha256_len_64",
        ),
    )
    op.create_index("ix_film_manifest_versions_film_id", "film_manifest_versions", ["film_id"])
    op.create_index("ix_film_manifest_versions_tenant_id", "film_manifest_versions", ["tenant_id"])
    op.create_index("ix_film_manifest_versions_timeline_job_id", "film_manifest_versions", ["timeline_job_id"])
    op.create_index("ix_film_manifest_versions_tenant_film", "film_manifest_versions", ["tenant_id", "film_id"])


def downgrade() -> None:
    op.drop_index("ix_film_manifest_versions_tenant_film", table_name="film_manifest_versions")
    op.drop_index("ix_film_manifest_versions_timeline_job_id", table_name="film_manifest_versions")
    op.drop_index("ix_film_manifest_versions_tenant_id", table_name="film_manifest_versions")
    op.drop_index("ix_film_manifest_versions_film_id", table_name="film_manifest_versions")
    op.drop_table("film_manifest_versions")

    op.drop_index("ix_film_manifests_tenant_updated", table_name="film_manifests")
    op.drop_index("ix_film_manifests_film_record_id", table_name="film_manifests")
    op.drop_index("ix_film_manifests_timeline_job_id", table_name="film_manifests")
    op.drop_index("ix_film_manifests_tenant_id", table_name="film_manifests")
    op.drop_table("film_manifests")

    op.drop_index("ix_film_ref_assets_tenant_ref", table_name="film_reference_assets")
    op.drop_index("ix_film_ref_assets_tenant_cat", table_name="film_reference_assets")
    op.drop_index("ix_film_reference_assets_tenant_id", table_name="film_reference_assets")
    op.drop_table("film_reference_assets")
