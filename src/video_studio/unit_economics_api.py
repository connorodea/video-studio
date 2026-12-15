"""REST routes for per-production unit economics joined to publication receipts, QA usable minutes,
authorized revenue, and post-publication platform metrics (VS-15-012).

GET    /v1/analytics/unit-economics/definitions                   canonical metric definitions & schema version
POST   /v1/analytics/unit-economics/record                        compute & upsert unit economics for one production
GET    /v1/analytics/unit-economics                               list stored records + format-separated summary
GET    /v1/analytics/unit-economics/summary                       format-separated aggregate rollups with denominators
GET    /v1/analytics/unit-economics/productions/{production_id}   records for one production (404 cross-tenant)
GET    /v1/analytics/unit-economics/publications/{publication_id} record for one receipt (404 cross-tenant)
GET    /v1/analytics/unit-economics/{record_id}                   single unit economics record (404 cross-tenant)
DELETE /v1/analytics/unit-economics/{record_id}                   delete one unit economics record (404 cross-tenant)
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field

from video_studio import unit_economics as ue
from video_studio.api import DbSession, TenantId
from video_studio.config import get_settings
from video_studio.observability import audit

router = APIRouter()


class UnitEconomicsRecordIn(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    production_id: uuid.UUID
    publication_receipt_id: uuid.UUID | None = None
    director_run_id: uuid.UUID | None = None
    youtube_analytics_record_id: uuid.UUID | None = None
    retention_snapshot_id: uuid.UUID | None = None
    video_format: str | None = Field(default=None, min_length=1, max_length=32)
    completed_videos: int | None = Field(default=None, ge=0)
    cost_items: list[dict[str, Any]] | None = None
    auto_collect_costs: bool = True
    final_qa: dict[str, Any] | None = None
    revenue: dict[str, Any] | None = None
    platform_metrics: dict[str, Any] | None = None


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, ue.UnitEconomicsNotFoundError):
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    if isinstance(exc, (ue.UnitEconomicsValidationError, ValueError)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    raise exc


@router.get("/v1/analytics/unit-economics/definitions")
def get_unit_economics_definitions(tenant_id: TenantId) -> dict:
    """Canonical unit-economics metric definitions, cost categories, revenue policy, and schema version."""
    _ = tenant_id
    return {
        "schema_version": ue.SCHEMA_VERSION,
        "cost_categories": list(ue.COST_CATEGORIES),
        "cost_item_statuses": list(ue.COST_ITEM_STATUSES),
        "qa_statuses": list(ue.QA_STATUSES),
        "revenue_statuses": list(ue.REVENUE_STATUSES),
        "metric_definitions": ue.metric_definitions_snapshot(),
    }


@router.post("/v1/analytics/unit-economics/record")
def record_unit_economics(body: UnitEconomicsRecordIn, tenant_id: TenantId, db: DbSession) -> dict:
    """Compute and idempotently store unit economics for one tenant-owned production."""
    final_qa_provided = "final_qa" in body.model_fields_set
    try:
        out = ue.record_production_unit_economics_db(
            db,
            get_settings(),
            tenant_id=tenant_id,
            production_id=body.production_id,
            publication_receipt_id=body.publication_receipt_id,
            director_run_id=body.director_run_id,
            youtube_analytics_record_id=body.youtube_analytics_record_id,
            retention_snapshot_id=body.retention_snapshot_id,
            video_format=body.video_format,
            completed_videos=body.completed_videos,
            cost_items=body.cost_items,
            auto_collect_costs=body.auto_collect_costs,
            final_qa=body.final_qa,
            final_qa_provided=final_qa_provided,
            revenue=body.revenue,
            platform_metrics=body.platform_metrics,
        )
    except (ue.UnitEconomicsNotFoundError, ue.UnitEconomicsValidationError, ValueError) as exc:
        db.rollback()
        _raise_http(exc)
    db.commit()
    audit(
        "unit_economics.recorded",
        record_id=out["record_id"],
        production_id=out["production_id"],
        publication_receipt_id=out["publication_receipt_id"],
        total_cost_usd=out["costs"]["total_usd"],
        qa_status=out["qa"]["status"],
        revenue_status=out["revenue"]["status"],
        feedback_loop_complete=out["feedback_loop_complete"],
    )
    return out


@router.get("/v1/analytics/unit-economics")
def list_unit_economics(
    tenant_id: TenantId,
    db: DbSession,
    production_id: uuid.UUID | None = None,
    publication_receipt_id: uuid.UUID | None = None,
    channel_profile_id: uuid.UUID | None = None,
    video_format: str | None = None,
    cost_status: ue.AggregateCostStatus | None = None,
    qa_status: ue.QAStatus | None = None,
    revenue_status: ue.RevenueStatus | None = None,
    feedback_loop_complete: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict:
    """List tenant-owned per-production unit economics records plus format-separated rollup summary."""
    try:
        rows = ue.list_unit_economics_db(
            db,
            tenant_id=tenant_id,
            production_id=production_id,
            publication_receipt_id=publication_receipt_id,
            channel_profile_id=channel_profile_id,
            video_format=video_format,
            cost_status=cost_status,
            qa_status=qa_status,
            revenue_status=revenue_status,
            feedback_loop_complete=feedback_loop_complete,
            limit=limit,
        )
    except (ue.UnitEconomicsNotFoundError, ue.UnitEconomicsValidationError, ValueError) as exc:
        _raise_http(exc)
    return {
        "count": len(rows),
        "records": [ue.row_to_dict(r) for r in rows],
        "summary": ue.summarize_unit_economics(rows, tenant_id=tenant_id),
        "schema_version": ue.SCHEMA_VERSION,
        "metric_definitions": ue.metric_definitions_snapshot(),
    }


@router.get("/v1/analytics/unit-economics/summary")
def get_unit_economics_summary(
    tenant_id: TenantId,
    db: DbSession,
    video_format: str | None = None,
    channel_profile_id: uuid.UUID | None = None,
    cost_status: ue.AggregateCostStatus | None = None,
) -> dict:
    """Format-separated unit economics rollups with denominators and authorized revenue totals."""
    try:
        rows = ue.list_unit_economics_db(
            db,
            tenant_id=tenant_id,
            video_format=video_format,
            channel_profile_id=channel_profile_id,
            cost_status=cost_status,
            limit=500,
        )
    except (ue.UnitEconomicsNotFoundError, ue.UnitEconomicsValidationError, ValueError) as exc:
        _raise_http(exc)
    return ue.summarize_unit_economics(rows, tenant_id=tenant_id)


@router.get("/v1/analytics/unit-economics/productions/{production_id}")
def get_production_unit_economics(production_id: uuid.UUID, tenant_id: TenantId, db: DbSession) -> dict:
    """Unit economics and joined feedback-loop record(s) for one tenant-owned production (404 cross-tenant)."""
    try:
        return ue.get_production_unit_economics_db(db, tenant_id=tenant_id, production_id=production_id)
    except ue.UnitEconomicsNotFoundError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/v1/analytics/unit-economics/publications/{publication_id}")
def get_publication_unit_economics(publication_id: uuid.UUID, tenant_id: TenantId, db: DbSession) -> dict:
    """Unit economics and joined feedback-loop record for one tenant-owned publication receipt (404 cross-tenant)."""
    try:
        return ue.get_publication_unit_economics_db(db, tenant_id=tenant_id, publication_id=publication_id)
    except ue.UnitEconomicsNotFoundError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/v1/analytics/unit-economics/{record_id}")
def get_unit_economics_record(record_id: uuid.UUID, tenant_id: TenantId, db: DbSession) -> dict:
    """Fetch one tenant-owned unit economics record (404 cross-tenant)."""
    try:
        return ue.get_unit_economics_db(db, tenant_id=tenant_id, record_id=record_id)
    except ue.UnitEconomicsNotFoundError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.delete("/v1/analytics/unit-economics/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_unit_economics_record(record_id: uuid.UUID, tenant_id: TenantId, db: DbSession) -> Response:
    """Delete one tenant-owned unit economics record (404 cross-tenant)."""
    try:
        ue.delete_unit_economics_db(db, tenant_id=tenant_id, record_id=record_id)
    except ue.UnitEconomicsNotFoundError as exc:
        db.rollback()
        _raise_http(exc)
    db.commit()
    audit("unit_economics.deleted", record_id=str(record_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
