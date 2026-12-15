"""MCP tools for per-production unit economics joined to publication receipts, QA usable minutes,
authorized revenue, and platform metrics (VS-15-012).

Every tool delegates to the real HTTP API via `Client` with the caller's API key, so tenant isolation,
QA usable-minute rules, authenticated-only revenue validation, and rate limits apply identically to REST and CLI.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field

AggregateCostStatus = Literal["reconciled", "estimated", "mixed"]
QAStatus = Literal["verified", "missing"]
RevenueStatus = Literal["available", "unavailable"]


def register(server, make_client, validate_uuid) -> None:
    @server.tool()
    def get_unit_economics_definitions() -> dict:
        """Return canonical unit-economics metric definitions, cost categories, revenue policy, and schema version."""
        return make_client().unit_economics_definitions()

    @server.tool()
    def record_unit_economics(
        production_id: Annotated[str, Field(description="Production job UUID (Job.id).")],
        publication_receipt_id: Annotated[
            str | None, Field(description="Optional publication receipt UUID (Publication.id).")
        ] = None,
        director_run_id: Annotated[
            str | None, Field(description="Optional Agentic Director run UUID (DirectorRun.id).")
        ] = None,
        youtube_analytics_record_id: Annotated[
            str | None, Field(description="Optional stored VS-12-007 YouTube Analytics record UUID.")
        ] = None,
        retention_snapshot_id: Annotated[
            str | None, Field(description="Optional stored VS-15-011 retention timeline snapshot UUID.")
        ] = None,
        video_format: Annotated[
            str | None, Field(description="Optional explicit format slug (e.g. 'short', 'long_form').")
        ] = None,
        completed_videos: Annotated[
            int | None, Field(ge=0, description="Optional completed videos denominator override (>= 0).")
        ] = None,
        cost_items: Annotated[
            list[dict[str, Any]] | None,
            Field(description="Optional cost line items (category job|provider|llm, status estimated|reconciled)."),
        ] = None,
        auto_collect_costs: Annotated[
            bool, Field(description="Whether to auto-collect recorded costs from DB ledger and job result.")
        ] = True,
        final_qa: Annotated[
            dict[str, Any] | None,
            Field(description="Optional final QA gate payload with measured_duration_s/media and defects."),
        ] = None,
        include_final_qa_null: Annotated[
            bool, Field(description="Set true to explicitly pass final_qa=null (no final QA record).")
        ] = False,
        revenue: Annotated[
            dict[str, Any] | None,
            Field(
                description=(
                    "Optional authenticated analytics revenue payload "
                    "(authenticated=true, source, retrieved_at, revenue_usd)."
                )
            ),
        ] = None,
        platform_metrics: Annotated[
            dict[str, Any] | None,
            Field(
                description="Optional authorized platform metrics joined to (production_id, publication_receipt_id)."
            ),
        ] = None,
    ) -> dict:
        """Compute and idempotently persist unit economics for one tenant-owned production."""
        body: dict[str, Any] = {
            "production_id": validate_uuid(production_id, "production_id"),
            "auto_collect_costs": auto_collect_costs,
        }
        if publication_receipt_id is not None:
            body["publication_receipt_id"] = validate_uuid(publication_receipt_id, "publication_receipt_id")
        if director_run_id is not None:
            body["director_run_id"] = validate_uuid(director_run_id, "director_run_id")
        if youtube_analytics_record_id is not None:
            body["youtube_analytics_record_id"] = validate_uuid(
                youtube_analytics_record_id, "youtube_analytics_record_id"
            )
        if retention_snapshot_id is not None:
            body["retention_snapshot_id"] = validate_uuid(retention_snapshot_id, "retention_snapshot_id")
        if video_format is not None:
            body["video_format"] = video_format
        if completed_videos is not None:
            body["completed_videos"] = completed_videos
        if cost_items is not None:
            body["cost_items"] = cost_items
        if final_qa is not None:
            body["final_qa"] = final_qa
        elif include_final_qa_null:
            body["final_qa"] = None
        if revenue is not None:
            body["revenue"] = revenue
        if platform_metrics is not None:
            body["platform_metrics"] = platform_metrics
        return make_client().record_unit_economics(body)

    @server.tool()
    def list_unit_economics(
        production_id: Annotated[str | None, Field(description="Optional production job UUID filter.")] = None,
        publication_receipt_id: Annotated[
            str | None, Field(description="Optional publication receipt UUID filter.")
        ] = None,
        channel_profile_id: Annotated[str | None, Field(description="Optional channel profile UUID filter.")] = None,
        video_format: Annotated[str | None, Field(description="Optional video format filter.")] = None,
        cost_status: Annotated[
            AggregateCostStatus | None, Field(description="Optional cost status filter: reconciled|estimated|mixed.")
        ] = None,
        qa_status: Annotated[QAStatus | None, Field(description="Optional QA status filter: verified|missing.")] = None,
        revenue_status: Annotated[
            RevenueStatus | None, Field(description="Optional revenue status filter: available|unavailable.")
        ] = None,
        feedback_loop_complete: Annotated[
            bool | None, Field(description="Optional filter for complete feedback-loop joins.")
        ] = None,
        limit: Annotated[int, Field(ge=1, le=500, description="Maximum records to return (1-500).")] = 100,
    ) -> dict:
        """List stored per-production unit economics records and format-separated summary."""
        return make_client().list_unit_economics(
            production_id=validate_uuid(production_id, "production_id") if production_id is not None else None,
            publication_receipt_id=(
                validate_uuid(publication_receipt_id, "publication_receipt_id")
                if publication_receipt_id is not None
                else None
            ),
            channel_profile_id=(
                validate_uuid(channel_profile_id, "channel_profile_id") if channel_profile_id is not None else None
            ),
            video_format=video_format,
            cost_status=cost_status,
            qa_status=qa_status,
            revenue_status=revenue_status,
            feedback_loop_complete=feedback_loop_complete,
            limit=limit,
        )

    @server.tool()
    def get_unit_economics_summary(
        video_format: Annotated[str | None, Field(description="Optional video format filter.")] = None,
        channel_profile_id: Annotated[str | None, Field(description="Optional channel profile UUID filter.")] = None,
        cost_status: Annotated[
            AggregateCostStatus | None, Field(description="Optional cost status filter: reconciled|estimated|mixed.")
        ] = None,
    ) -> dict:
        """Return format-separated aggregate unit economics rollups with denominators and authorized revenue."""
        return make_client().unit_economics_summary(
            video_format=video_format,
            channel_profile_id=(
                validate_uuid(channel_profile_id, "channel_profile_id") if channel_profile_id is not None else None
            ),
            cost_status=cost_status,
        )

    @server.tool()
    def get_production_unit_economics(
        production_id: Annotated[str, Field(description="Production job UUID (Job.id).")],
    ) -> dict:
        """Fetch unit economics records linked to one tenant-owned production job (404 cross-tenant)."""
        return make_client().get_production_unit_economics(validate_uuid(production_id, "production_id"))

    @server.tool()
    def get_publication_unit_economics(
        publication_id: Annotated[str, Field(description="Publication receipt UUID (Publication.id).")],
    ) -> dict:
        """Fetch unit economics record joined to one tenant-owned publication receipt (404 cross-tenant)."""
        return make_client().get_publication_unit_economics(validate_uuid(publication_id, "publication_id"))

    @server.tool()
    def get_unit_economics(
        record_id: Annotated[str, Field(description="Stored unit economics record UUID.")],
    ) -> dict:
        """Fetch one stored unit economics record by ID (404 cross-tenant)."""
        return make_client().get_unit_economics(validate_uuid(record_id, "record_id"))

    @server.tool()
    def delete_unit_economics(
        record_id: Annotated[str, Field(description="Stored unit economics record UUID to delete.")],
    ) -> dict:
        """Delete one tenant-owned unit economics record (404 cross-tenant)."""
        rid = validate_uuid(record_id, "record_id")
        make_client().delete_unit_economics(rid)
        return {"deleted": True, "record_id": rid}
