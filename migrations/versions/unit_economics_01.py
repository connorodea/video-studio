"""Production unit economics table joining costs, QA usable minutes, authorized revenue, and metrics (VS-15-012).

Revision ID: unit_economics_01
Revises: billing_plans_v2_01
"""

import sqlalchemy as sa
from alembic import op

revision = "unit_economics_01"
down_revision = "billing_plans_v2_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "production_unit_economics",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("production_id", sa.Uuid(), sa.ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "publication_receipt_id",
            sa.Uuid(),
            sa.ForeignKey("publications.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "director_run_id",
            sa.Uuid(),
            sa.ForeignKey("director_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "channel_profile_id",
            sa.Uuid(),
            sa.ForeignKey("channel_profiles.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "youtube_analytics_record_id",
            sa.Uuid(),
            sa.ForeignKey("youtube_video_analytics.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "retention_snapshot_id",
            sa.Uuid(),
            sa.ForeignKey("retention_timeline_snapshots.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("external_video_id", sa.String(128), nullable=True),
        sa.Column("platform", sa.String(32), nullable=True),
        sa.Column("artifact_sha256", sa.String(64), nullable=True),
        sa.Column("metadata_version", sa.Integer(), nullable=True),
        sa.Column("video_format", sa.String(32), nullable=False, server_default="unknown"),
        sa.Column("format_metadata", sa.JSON(), nullable=False),
        sa.Column("job_cost_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("job_reconciled_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("job_estimated_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("job_cost_status", sa.String(16), nullable=False, server_default="reconciled"),
        sa.Column("provider_cost_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("provider_reconciled_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("provider_estimated_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("provider_cost_status", sa.String(16), nullable=False, server_default="reconciled"),
        sa.Column("llm_cost_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("llm_reconciled_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("llm_estimated_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("llm_cost_status", sa.String(16), nullable=False, server_default="reconciled"),
        sa.Column("total_cost_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("reconciled_cost_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("estimated_cost_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("cost_status", sa.String(16), nullable=False, server_default="reconciled"),
        sa.Column("cost_items", sa.JSON(), nullable=False),
        sa.Column("completed_videos_denominator", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_per_completed_video_usd", sa.Float(), nullable=True),
        sa.Column("qa_status", sa.String(16), nullable=False, server_default="missing"),
        sa.Column("measured_duration_s", sa.Float(), nullable=True),
        sa.Column("defect_duration_s", sa.Float(), nullable=True),
        sa.Column("usable_duration_s", sa.Float(), nullable=True),
        sa.Column("usable_minutes_denominator", sa.Float(), nullable=True),
        sa.Column("cost_per_usable_minute_usd", sa.Float(), nullable=True),
        sa.Column("qa_record", sa.JSON(), nullable=True),
        sa.Column("revenue_status", sa.String(16), nullable=False, server_default="unavailable"),
        sa.Column("revenue_authenticated", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("revenue_micros", sa.BigInteger(), nullable=True),
        sa.Column("revenue_usd", sa.Float(), nullable=True),
        sa.Column("revenue_currency", sa.String(8), nullable=True),
        sa.Column("revenue_source", sa.String(64), nullable=True),
        sa.Column("revenue_retrieved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revenue_period_start", sa.Date(), nullable=True),
        sa.Column("revenue_period_end", sa.Date(), nullable=True),
        sa.Column("net_margin_usd", sa.Float(), nullable=True),
        sa.Column("roi_ratio", sa.Float(), nullable=True),
        sa.Column("platform_metrics", sa.JSON(), nullable=True),
        sa.Column("feedback_loop_complete", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("schema_version", sa.String(64), nullable=False, server_default="unit_economics.v1"),
        sa.Column("metric_definitions", sa.JSON(), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_production_unit_economics"),
        sa.CheckConstraint("job_cost_micros >= 0", name="ck_production_unit_economics_job_cost_nonneg"),
        sa.CheckConstraint("job_reconciled_micros >= 0", name="ck_production_unit_economics_job_reconciled_nonneg"),
        sa.CheckConstraint("job_estimated_micros >= 0", name="ck_production_unit_economics_job_estimated_nonneg"),
        sa.CheckConstraint(
            "job_cost_micros = job_reconciled_micros + job_estimated_micros",
            name="ck_production_unit_economics_job_cost_sum",
        ),
        sa.CheckConstraint(
            "job_cost_status IN ('reconciled', 'estimated', 'mixed')",
            name="ck_production_unit_economics_job_cost_status_valid",
        ),
        sa.CheckConstraint("provider_cost_micros >= 0", name="ck_production_unit_economics_provider_cost_nonneg"),
        sa.CheckConstraint(
            "provider_reconciled_micros >= 0", name="ck_production_unit_economics_provider_reconciled_nonneg"
        ),
        sa.CheckConstraint(
            "provider_estimated_micros >= 0", name="ck_production_unit_economics_provider_estimated_nonneg"
        ),
        sa.CheckConstraint(
            "provider_cost_micros = provider_reconciled_micros + provider_estimated_micros",
            name="ck_production_unit_economics_provider_cost_sum",
        ),
        sa.CheckConstraint(
            "provider_cost_status IN ('reconciled', 'estimated', 'mixed')",
            name="ck_production_unit_economics_provider_cost_status_valid",
        ),
        sa.CheckConstraint("llm_cost_micros >= 0", name="ck_production_unit_economics_llm_cost_nonneg"),
        sa.CheckConstraint("llm_reconciled_micros >= 0", name="ck_production_unit_economics_llm_reconciled_nonneg"),
        sa.CheckConstraint("llm_estimated_micros >= 0", name="ck_production_unit_economics_llm_estimated_nonneg"),
        sa.CheckConstraint(
            "llm_cost_micros = llm_reconciled_micros + llm_estimated_micros",
            name="ck_production_unit_economics_llm_cost_sum",
        ),
        sa.CheckConstraint(
            "llm_cost_status IN ('reconciled', 'estimated', 'mixed')",
            name="ck_production_unit_economics_llm_cost_status_valid",
        ),
        sa.CheckConstraint(
            "total_cost_micros = job_cost_micros + provider_cost_micros + llm_cost_micros",
            name="ck_production_unit_economics_total_cost_category_sum",
        ),
        sa.CheckConstraint(
            "total_cost_micros = reconciled_cost_micros + estimated_cost_micros",
            name="ck_production_unit_economics_total_cost_status_sum",
        ),
        sa.CheckConstraint(
            "cost_status IN ('reconciled', 'estimated', 'mixed')",
            name="ck_production_unit_economics_cost_status_valid",
        ),
        sa.CheckConstraint(
            "completed_videos_denominator >= 0", name="ck_production_unit_economics_completed_videos_nonneg"
        ),
        sa.CheckConstraint(
            "(completed_videos_denominator = 0 AND cost_per_completed_video_usd IS NULL) OR "
            "(completed_videos_denominator > 0 AND cost_per_completed_video_usd IS NOT NULL "
            "AND cost_per_completed_video_usd >= 0)",
            name="ck_production_unit_economics_cost_per_video_denom_consistent",
        ),
        sa.CheckConstraint("qa_status IN ('verified', 'missing')", name="ck_production_unit_economics_qa_status_valid"),
        sa.CheckConstraint(
            "(qa_status = 'missing' AND measured_duration_s IS NULL AND defect_duration_s IS NULL AND "
            "usable_duration_s IS NULL AND usable_minutes_denominator IS NULL AND "
            "cost_per_usable_minute_usd IS NULL) OR "
            "(qa_status = 'verified' AND measured_duration_s IS NOT NULL AND measured_duration_s > 0 AND "
            "defect_duration_s IS NOT NULL AND defect_duration_s >= 0 AND "
            "usable_duration_s IS NOT NULL AND usable_duration_s >= 0 AND "
            "usable_minutes_denominator IS NOT NULL AND usable_minutes_denominator >= 0)",
            name="ck_production_unit_economics_qa_usable_minutes_consistent",
        ),
        sa.CheckConstraint(
            "((usable_minutes_denominator IS NULL OR usable_minutes_denominator <= 0) "
            "AND cost_per_usable_minute_usd IS NULL) OR "
            "(usable_minutes_denominator > 0 AND cost_per_usable_minute_usd IS NOT NULL "
            "AND cost_per_usable_minute_usd >= 0)",
            name="ck_production_unit_economics_cost_per_usable_minute_denom_consistent",
        ),
        sa.CheckConstraint(
            "revenue_status IN ('available', 'unavailable')",
            name="ck_production_unit_economics_revenue_status_valid",
        ),
        sa.CheckConstraint(
            "(revenue_status = 'unavailable' AND revenue_authenticated = false AND "
            "revenue_micros IS NULL AND revenue_usd IS NULL AND "
            "net_margin_usd IS NULL AND roi_ratio IS NULL) OR "
            "(revenue_status = 'available' AND revenue_authenticated = true AND "
            "revenue_micros IS NOT NULL AND revenue_micros >= 0 AND "
            "revenue_usd IS NOT NULL AND revenue_usd >= 0 AND "
            "revenue_source IS NOT NULL AND revenue_retrieved_at IS NOT NULL)",
            name="ck_production_unit_economics_revenue_authenticated_only",
        ),
    )
    op.create_index("ix_production_unit_economics_tenant_id", "production_unit_economics", ["tenant_id"])
    op.create_index("ix_production_unit_economics_production_id", "production_unit_economics", ["production_id"])
    op.create_index(
        "ix_production_unit_economics_publication_receipt_id",
        "production_unit_economics",
        ["publication_receipt_id"],
    )
    op.create_index("ix_production_unit_economics_director_run_id", "production_unit_economics", ["director_run_id"])
    op.create_index(
        "ix_production_unit_economics_channel_profile_id",
        "production_unit_economics",
        ["channel_profile_id"],
    )
    op.create_index(
        "ix_production_unit_economics_youtube_analytics_record_id",
        "production_unit_economics",
        ["youtube_analytics_record_id"],
    )
    op.create_index(
        "ix_production_unit_economics_retention_snapshot_id",
        "production_unit_economics",
        ["retention_snapshot_id"],
    )
    op.create_index("ix_prod_unit_econ_tenant_prod", "production_unit_economics", ["tenant_id", "production_id"])
    op.create_index(
        "ix_prod_unit_econ_tenant_pub",
        "production_unit_economics",
        ["tenant_id", "publication_receipt_id"],
    )
    op.create_index("ix_prod_unit_econ_tenant_format", "production_unit_economics", ["tenant_id", "video_format"])
    op.create_index(
        "uq_prod_unit_econ_tenant_prod_pub",
        "production_unit_economics",
        ["tenant_id", "production_id", "publication_receipt_id"],
        unique=True,
        postgresql_where=sa.text("publication_receipt_id IS NOT NULL"),
    )
    op.create_index(
        "uq_prod_unit_econ_tenant_prod_nopub",
        "production_unit_economics",
        ["tenant_id", "production_id"],
        unique=True,
        postgresql_where=sa.text("publication_receipt_id IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_prod_unit_econ_tenant_prod_nopub", table_name="production_unit_economics")
    op.drop_index("uq_prod_unit_econ_tenant_prod_pub", table_name="production_unit_economics")
    op.drop_index("ix_prod_unit_econ_tenant_format", table_name="production_unit_economics")
    op.drop_index("ix_prod_unit_econ_tenant_pub", table_name="production_unit_economics")
    op.drop_index("ix_prod_unit_econ_tenant_prod", table_name="production_unit_economics")
    op.drop_index("ix_production_unit_economics_retention_snapshot_id", table_name="production_unit_economics")
    op.drop_index("ix_production_unit_economics_youtube_analytics_record_id", table_name="production_unit_economics")
    op.drop_index("ix_production_unit_economics_channel_profile_id", table_name="production_unit_economics")
    op.drop_index("ix_production_unit_economics_director_run_id", table_name="production_unit_economics")
    op.drop_index("ix_production_unit_economics_publication_receipt_id", table_name="production_unit_economics")
    op.drop_index("ix_production_unit_economics_production_id", table_name="production_unit_economics")
    op.drop_index("ix_production_unit_economics_tenant_id", table_name="production_unit_economics")
    op.drop_table("production_unit_economics")
