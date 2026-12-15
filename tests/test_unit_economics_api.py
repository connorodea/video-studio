"""Postgres-backed REST API, DB constraint, and conversational agent integration tests for VS-15-012
(Unit economics per production: cost per completed video & per usable minute, QA gate defects,
authenticated-only revenue, feedback-loop join, and strict 404 tenant isolation).

All tests use offline fixtures and make zero live API calls.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy.exc import IntegrityError

import video_studio.api  # noqa: F401
from video_studio import unit_economics as ue
from video_studio import youtube_analytics as yta
from video_studio.agent import tools as agent_tools
from video_studio.db import (
    AgentLedgerEntry,
    ChannelProfile,
    Job,
    JobStatus,
    PostMetricSnapshot,
    ProductionUnitEconomicsRow,
    Publication,
    PublicationState,
    session_scope,
)

pytestmark = pytest.mark.db

RETRIEVED_AT = datetime(2026, 12, 14, 18, 0, 0, tzinfo=UTC)


def _seed_published_production(
    tenant_id: uuid.UUID,
    *,
    video_format: str = "long_form",
    with_final_qa: bool = True,
    with_ledger_costs: bool = True,
    with_yt_analytics: bool = True,
    with_post_metrics: bool = True,
    external_video_id: str | None = None,
) -> dict[str, uuid.UUID | str]:
    now = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
    ext_id = external_video_id or f"yt_ue_{uuid.uuid4().hex[:8]}"
    sha = uuid.uuid4().hex + uuid.uuid4().hex

    result_payload: dict = {
        "width": 1920 if video_format == "long_form" else 1080,
        "height": 1080 if video_format == "long_form" else 1920,
        "duration_ms": 186_000 if video_format == "long_form" else 48_000,
        "job_cost_usd": 0.02,
        "job_cost_reconciled": False,
    }
    if with_final_qa:
        result_payload["final_qa"] = {
            "source": "director_final_qa",
            "passed": True,
            "media": {
                "duration_s": 186.0 if video_format == "long_form" else 48.0,
                "loudness_lufs": -14.2,
                "black": [{"start_s": 10.0, "end_s": 12.0}],
                "frozen": [{"start_s": 60.0, "end_s": 64.0}] if video_format == "long_form" else [],
                "silent": [],
                "problems": ["black picture 2.0s at 10.0s"],
                "artifact_sha256": {"output.mp4": sha},
            },
        }

    with session_scope() as db:
        ch = ChannelProfile(
            tenant_id=tenant_id,
            slug=f"ue-{uuid.uuid4().hex[:8]}",
            name="Unit Economics Channel",
            youtube_channel_id="UC_UE_123456789012345678",
            created_at=now,
            updated_at=now,
        )
        db.add(ch)
        db.flush()

        job = Job(
            tenant_id=tenant_id,
            channel_profile_id=ch.id,
            topic=f"Unit economics fixture ({video_format})",
            template="landscape-explainer" if video_format == "long_form" else "bold",
            options={"aspect_ratio": "16:9" if video_format == "long_form" else "9:16"},
            status=JobStatus.SUCCEEDED,
            result=result_payload,
            created_at=now,
            finished_at=now,
        )
        db.add(job)
        db.flush()

        if with_ledger_costs:
            # Reconciled provider call ($0.18)
            db.add(
                AgentLedgerEntry(
                    tenant_id=tenant_id,
                    job_id=job.id,
                    entry_kind="provider",
                    state="settled",
                    provider="fish_audio",
                    operation="tts.synthesize",
                    model="drama-3",
                    price_version="v1",
                    reserved_micros=250_000,
                    actual_micros=180_000,
                    created_at=now,
                    settled_at=now,
                )
            )
            # Released provider reservation ($0.00 reconciled)
            db.add(
                AgentLedgerEntry(
                    tenant_id=tenant_id,
                    job_id=job.id,
                    entry_kind="provider",
                    state="released",
                    provider="replicate",
                    operation="image.generate",
                    model="flux",
                    price_version="v1",
                    reserved_micros=50_000,
                    actual_micros=0,
                    created_at=now,
                    settled_at=now,
                )
            )
            # Reconciled LLM call ($0.20) + estimated/uncertain LLM reservation ($0.05)
            db.add(
                AgentLedgerEntry(
                    tenant_id=tenant_id,
                    job_id=job.id,
                    entry_kind="agent",
                    state="settled",
                    provider="openrouter",
                    operation="director.script",
                    model="anthropic/claude-haiku-5.5",
                    price_version="v1",
                    reserved_micros=300_000,
                    actual_micros=200_000,
                    created_at=now,
                    settled_at=now,
                )
            )
            db.add(
                AgentLedgerEntry(
                    tenant_id=tenant_id,
                    job_id=job.id,
                    entry_kind="agent",
                    state="uncertain",
                    provider="openrouter",
                    operation="director.vision",
                    model="anthropic/claude-haiku-5.5",
                    price_version="v1",
                    reserved_micros=50_000,
                    actual_micros=None,
                    created_at=now,
                )
            )

        pub = Publication(
            tenant_id=tenant_id,
            channel_profile_id=ch.id,
            platform="youtube",
            job_id=job.id,
            state=PublicationState.PUBLISHED,
            artifact_path="/data/output.mp4",
            artifact_sha256=sha,
            meta={"title": "Fixture Video", "kind": video_format},
            metadata_version=2,
            approved_metadata_version=2,
            approved_artifact_sha256=sha,
            approved_at=now,
            external_video_id=ext_id,
            created_at=now,
            updated_at=now,
        )
        db.add(pub)
        db.flush()

        yt_rec_id: uuid.UUID | None = None
        if with_yt_analytics:
            yt_rec = yta.upsert_db_record(
                db,
                yta.VideoAnalyticsRecord(
                    record_id=str(uuid.uuid4()),
                    tenant_id=tenant_id,
                    external_video_id=ext_id,
                    publication_id=pub.id,
                    job_id=job.id,
                    channel_profile_id=ch.id,
                    video_format=video_format,
                    period_start=date(2026, 12, 1),
                    period_end=date(2026, 12, 14),
                    retrieved_at=RETRIEVED_AT,
                    views=14250,
                    watch_time_minutes=28500.0,
                    avg_view_duration_seconds=120.0,
                    avg_view_percentage=64.5,
                    subscribers_gained=210,
                    subscribers_lost=12,
                    likes=950,
                    comments=84,
                    shares=130,
                    impressions=190000 if video_format == "long_form" else None,
                    impressions_ctr=7.5 if video_format == "long_form" else None,
                    retention_curve=None,
                ),
            )
            yt_rec_id = uuid.UUID(yt_rec.record_id)

        if with_post_metrics:
            db.add(
                PostMetricSnapshot(
                    tenant_id=tenant_id,
                    publication_id=pub.id,
                    platform="youtube",
                    external_post_id=ext_id,
                    metric_date=date(2026, 12, 14),
                    views=14250,
                    watch_seconds=1_710_000.0,
                    likes=950,
                    comments=84,
                    shares=130,
                    impressions=190000 if video_format == "long_form" else None,
                    source="offline_fixture",
                    synced_at=RETRIEVED_AT,
                )
            )
        db.flush()
        return {
            "channel_profile_id": ch.id,
            "production_id": job.id,
            "publication_receipt_id": pub.id,
            "youtube_analytics_record_id": yt_rec_id or "",
            "external_video_id": ext_id,
            "artifact_sha256": sha,
        }


def test_unit_economics_definitions_and_feedback_loop_join_fixture(client, make_tenant):
    tenant_id_str, headers = make_tenant()
    tenant_id = uuid.UUID(tenant_id_str)
    seeded = _seed_published_production(tenant_id, video_format="long_form")

    defs = client.get("/v1/analytics/unit-economics/definitions", headers=headers)
    assert defs.status_code == 200, defs.text
    assert defs.json()["schema_version"] == "unit_economics.v1"
    assert set(defs.json()["cost_categories"]) == {"job", "provider", "llm"}

    # Record unit economics with auto-collected DB costs (job $0.02 est, provider $0.18 rec, LLM $0.25)
    # and authenticated revenue ($18.45) joined on production_id + publication_receipt_id.
    resp = client.post(
        "/v1/analytics/unit-economics/record",
        headers=headers,
        json={
            "production_id": str(seeded["production_id"]),
            "publication_receipt_id": str(seeded["publication_receipt_id"]),
            "revenue": {
                "authenticated": True,
                "source": "youtube_analytics_api",
                "revenue_usd": 18.45,
                "currency": "USD",
                "retrieved_at": RETRIEVED_AT.isoformat(),
                "period_start": "2026-12-01",
                "period_end": "2026-12-14",
            },
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    # Acceptance 1: exact cost sum of job + provider + LLM, each flagged estimated or reconciled, with denominators
    assert body["costs"]["by_category"]["job"]["total_usd"] == pytest.approx(0.02)
    assert body["costs"]["by_category"]["job"]["status"] == "estimated"
    assert body["costs"]["by_category"]["provider"]["total_usd"] == pytest.approx(0.18)
    assert body["costs"]["by_category"]["provider"]["status"] == "reconciled"
    assert body["costs"]["by_category"]["llm"]["total_usd"] == pytest.approx(0.25)
    assert body["costs"]["by_category"]["llm"]["reconciled_usd"] == pytest.approx(0.20)
    assert body["costs"]["by_category"]["llm"]["estimated_usd"] == pytest.approx(0.05)
    assert body["costs"]["by_category"]["llm"]["status"] == "mixed"
    assert body["costs"]["total_usd"] == pytest.approx(0.45)
    assert body["costs"]["reconciled_usd"] == pytest.approx(0.38)
    assert body["costs"]["estimated_usd"] == pytest.approx(0.07)
    assert body["costs"]["status"] == "mixed"

    # Acceptance 2: usable minutes = (186s - 2s black - 4s frozen) / 60 = 3.0 minutes -> $0.15/usable minute
    assert body["qa"]["status"] == "verified"
    assert body["qa"]["measured_duration_s"] == pytest.approx(186.0)
    assert body["qa"]["defect_duration_s"] == pytest.approx(6.0)
    assert body["qa"]["usable_duration_s"] == pytest.approx(180.0)
    assert body["qa"]["usable_minutes"] == pytest.approx(3.0)
    assert body["unit_economics"]["denominators"]["completed_videos"] == 1
    assert body["unit_economics"]["denominators"]["usable_minutes"] == pytest.approx(3.0)
    assert body["unit_economics"]["cost_per_completed_video_usd"] == pytest.approx(0.45)
    assert body["unit_economics"]["cost_per_usable_minute_usd"] == pytest.approx(0.15)

    # Acceptance 3: authenticated revenue stored with margin/ROI
    assert body["revenue"]["status"] == "available"
    assert body["revenue"]["authenticated"] is True
    assert body["revenue"]["revenue_usd"] == pytest.approx(18.45)
    assert body["revenue"]["net_margin_usd"] == pytest.approx(18.0)

    # Acceptance 4: cost, format & platform metrics join on production_id and publication_receipt_id
    assert body["production_id"] == str(seeded["production_id"])
    assert body["publication_receipt_id"] == str(seeded["publication_receipt_id"])
    assert body["publication_receipt"]["external_video_id"] == seeded["external_video_id"]
    assert body["publication_receipt"]["artifact_sha256"] == seeded["artifact_sha256"]
    assert body["publication_receipt"]["metadata_version"] == 2
    assert body["video_format"] == "long_form"
    assert body["platform_metrics"]["youtube_analytics"]["views"] == 14250
    assert body["platform_metrics"]["youtube_analytics"]["impressions_ctr"] == pytest.approx(7.5)
    assert body["platform_metrics"]["post_metrics"]["views"] == 14250
    assert body["feedback_loop_complete"] is True

    # Idempotent upsert on re-record updates in place without creating duplicates
    again = client.post(
        "/v1/analytics/unit-economics/record",
        headers=headers,
        json={
            "production_id": str(seeded["production_id"]),
            "publication_receipt_id": str(seeded["publication_receipt_id"]),
        },
    )
    assert again.status_code == 200
    assert again.json()["record_id"] == body["record_id"]
    # Omitting revenue on re-record stores unavailable (never keeps stale estimate)
    assert again.json()["revenue"]["status"] == "unavailable"
    assert again.json()["revenue"]["revenue_usd"] is None

    # Fetch by production_id, publication_id, record_id, list, and summary
    by_prod = client.get(f"/v1/analytics/unit-economics/productions/{seeded['production_id']}", headers=headers)
    assert by_prod.status_code == 200
    assert by_prod.json()["count"] == 1
    assert by_prod.json()["records"][0]["record_id"] == body["record_id"]

    by_pub = client.get(
        f"/v1/analytics/unit-economics/publications/{seeded['publication_receipt_id']}", headers=headers
    )
    assert by_pub.status_code == 200
    assert by_pub.json()["record_id"] == body["record_id"]

    by_id = client.get(f"/v1/analytics/unit-economics/{body['record_id']}", headers=headers)
    assert by_id.status_code == 200
    assert by_id.json()["record_id"] == body["record_id"]


def test_missing_final_qa_has_no_usable_minutes_and_unavailable_revenue(client, make_tenant):
    tenant_id_str, headers = make_tenant()
    tenant_id = uuid.UUID(tenant_id_str)
    seeded = _seed_published_production(
        tenant_id,
        video_format="short",
        with_final_qa=False,
        with_yt_analytics=False,
        with_post_metrics=False,
    )

    resp = client.post(
        "/v1/analytics/unit-economics/record",
        headers=headers,
        json={"production_id": str(seeded["production_id"])},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    # Acceptance 2 (negative): no final QA record -> no usable-minute value and no cost/usable-min
    assert body["qa"]["status"] == "missing"
    assert body["qa"]["measured_duration_s"] is None
    assert body["qa"]["defect_duration_s"] is None
    assert body["qa"]["usable_duration_s"] is None
    assert body["qa"]["usable_minutes"] is None
    assert body["unit_economics"]["denominators"]["usable_minutes"] is None
    assert body["unit_economics"]["cost_per_usable_minute_usd"] is None
    # Completed video denominator still computes cost_per_completed_video_usd
    assert body["unit_economics"]["denominators"]["completed_videos"] == 1
    assert body["unit_economics"]["cost_per_completed_video_usd"] == pytest.approx(0.45)

    # Acceptance 3 (negative): no authenticated revenue -> unavailable (never 0.0)
    assert body["revenue"]["status"] == "unavailable"
    assert body["revenue"]["authenticated"] is False
    assert body["revenue"]["revenue_usd"] is None
    assert body["revenue"]["net_margin_usd"] is None
    assert body["revenue"]["roi_ratio"] is None


def test_unauthenticated_or_estimated_revenue_is_rejected_422(client, make_tenant):
    tenant_id_str, headers = make_tenant()
    tenant_id = uuid.UUID(tenant_id_str)
    seeded = _seed_published_production(tenant_id, video_format="short", with_yt_analytics=False)

    for bad_rev in (
        {
            "authenticated": False,
            "source": "youtube_analytics_api",
            "revenue_usd": 4.2,
            "retrieved_at": RETRIEVED_AT.isoformat(),
        },
        {
            "authenticated": True,
            "source": "youtube_analytics_api",
            "rpm": 3.5,
            "revenue_usd": 4.2,
            "retrieved_at": RETRIEVED_AT.isoformat(),
        },
        {
            "authenticated": True,
            "source": "estimated_rpm",
            "revenue_usd": 4.2,
            "retrieved_at": RETRIEVED_AT.isoformat(),
        },
    ):
        resp = client.post(
            "/v1/analytics/unit-economics/record",
            headers=headers,
            json={"production_id": str(seeded["production_id"]), "revenue": bad_rev},
        )
        assert resp.status_code == 422, resp.text


def test_offline_feedback_loop_fixture_end_to_end_via_api(client, make_tenant):
    """Demonstrates the feedback-loop gate in docs/agent/AIVIDIO_NATIVE_PRODUCTION_PROMPT.md section 7."""
    tenant_id_str, headers = make_tenant()
    tenant_id = uuid.UUID(tenant_id_str)
    seeded = _seed_published_production(
        tenant_id,
        video_format="long_form",
        with_final_qa=False,
        with_ledger_costs=False,
        with_yt_analytics=False,
        with_post_metrics=False,
    )
    fixture_payload = ue.build_offline_feedback_loop_fixture(
        production_id=seeded["production_id"],
        publication_receipt_id=seeded["publication_receipt_id"],
        external_video_id=str(seeded["external_video_id"]),
        artifact_sha256=str(seeded["artifact_sha256"]),
    )
    fixture_payload["auto_collect_costs"] = False

    resp = client.post("/v1/analytics/unit-economics/record", headers=headers, json=fixture_payload)
    assert resp.status_code == 200, resp.text
    out = resp.json()
    assert out["feedback_loop_complete"] is True
    assert out["costs"]["total_usd"] == pytest.approx(0.45)
    assert out["unit_economics"]["cost_per_completed_video_usd"] == pytest.approx(0.45)
    assert out["unit_economics"]["cost_per_usable_minute_usd"] == pytest.approx(0.15)
    assert out["unit_economics"]["denominators"]["usable_minutes"] == pytest.approx(3.0)
    assert out["revenue"]["status"] == "available"
    assert out["revenue"]["revenue_usd"] == pytest.approx(18.45)
    assert out["platform_metrics"]["views"] == 14250


def test_summary_separates_formats_and_excludes_missing_qa_from_usable_minute_denominator(client, make_tenant):
    tenant_id_str, headers = make_tenant()
    tenant_id = uuid.UUID(tenant_id_str)
    s_long = _seed_published_production(tenant_id, video_format="long_form", with_final_qa=True)
    s_short = _seed_published_production(tenant_id, video_format="short", with_final_qa=False)

    assert (
        client.post(
            "/v1/analytics/unit-economics/record",
            headers=headers,
            json={"production_id": str(s_long["production_id"])},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/v1/analytics/unit-economics/record",
            headers=headers,
            json={"production_id": str(s_short["production_id"])},
        ).status_code
        == 200
    )

    summary = client.get("/v1/analytics/unit-economics/summary", headers=headers)
    assert summary.status_code == 200, summary.text
    data = summary.json()
    assert data["overall"]["production_count"] == 2
    assert data["overall"]["denominators"]["completed_videos"] == 2
    assert data["overall"]["denominators"]["qa_verified_productions"] == 1
    assert data["overall"]["denominators"]["qa_missing_productions"] == 1
    assert data["overall"]["denominators"]["usable_minutes"] == pytest.approx(3.0)
    # Overall cost/usable-min divides ONLY QA-verified production cost ($0.45) by usable minutes (3.0m) = $0.15/min!
    assert data["overall"]["cost_per_usable_minute_usd"] == pytest.approx(0.15)
    assert set(data["by_format"].keys()) == {"long_form", "short"}
    assert data["by_format"]["short"]["denominators"]["usable_minutes"] is None
    assert data["by_format"]["short"]["cost_per_usable_minute_usd"] is None
    assert data["by_format"]["long_form"]["cost_per_usable_minute_usd"] == pytest.approx(0.15)


def test_db_check_constraints_reject_missing_qa_usable_minutes_and_unauthenticated_revenue(make_tenant):
    tenant_id_str, _ = make_tenant()
    tenant_id = uuid.UUID(tenant_id_str)
    seeded = _seed_published_production(tenant_id, video_format="short")
    now = RETRIEVED_AT

    with pytest.raises(IntegrityError):
        with session_scope() as db:
            db.add(
                ProductionUnitEconomicsRow(
                    tenant_id=tenant_id,
                    production_id=seeded["production_id"],
                    qa_status="missing",
                    usable_minutes_denominator=1.5,
                    format_metadata={},
                    cost_items=[],
                    metric_definitions={},
                    computed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            db.flush()

    with pytest.raises(IntegrityError):
        with session_scope() as db:
            db.add(
                ProductionUnitEconomicsRow(
                    tenant_id=tenant_id,
                    production_id=seeded["production_id"],
                    revenue_status="available",
                    revenue_authenticated=False,
                    revenue_micros=5_000_000,
                    revenue_usd=5.0,
                    revenue_source="estimated",
                    revenue_retrieved_at=now,
                    format_metadata={},
                    cost_items=[],
                    metric_definitions={},
                    computed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            db.flush()


def test_strict_tenant_isolation_404_across_all_unit_economics_resources_and_agent_tools(client, make_tenant):
    tenant_a_str, headers_a = make_tenant()
    tenant_b_str, headers_b = make_tenant()
    tenant_a = uuid.UUID(tenant_a_str)
    tenant_b = uuid.UUID(tenant_b_str)

    seeded_a = _seed_published_production(tenant_a, video_format="long_form")
    seeded_b = _seed_published_production(tenant_b, video_format="short", with_yt_analytics=False)

    created = client.post(
        "/v1/analytics/unit-economics/record",
        headers=headers_a,
        json={"production_id": str(seeded_a["production_id"])},
    )
    assert created.status_code == 200, created.text
    record_id = created.json()["record_id"]

    # Tenant B gets 404 on every direct resource owned by Tenant A
    assert client.get(f"/v1/analytics/unit-economics/{record_id}", headers=headers_b).status_code == 404
    assert client.delete(f"/v1/analytics/unit-economics/{record_id}", headers=headers_b).status_code == 404
    assert (
        client.get(
            f"/v1/analytics/unit-economics/productions/{seeded_a['production_id']}", headers=headers_b
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/v1/analytics/unit-economics/publications/{seeded_a['publication_receipt_id']}", headers=headers_b
        ).status_code
        == 404
    )
    # Tenant B cannot record against Tenant A's production, publication receipt, or YouTube analytics record
    assert (
        client.post(
            "/v1/analytics/unit-economics/record",
            headers=headers_b,
            json={"production_id": str(seeded_a["production_id"])},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/v1/analytics/unit-economics/record",
            headers=headers_b,
            json={
                "production_id": str(seeded_b["production_id"]),
                "publication_receipt_id": str(seeded_a["publication_receipt_id"]),
            },
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/v1/analytics/unit-economics/record",
            headers=headers_b,
            json={
                "production_id": str(seeded_b["production_id"]),
                "youtube_analytics_record_id": str(seeded_a["youtube_analytics_record_id"]),
            },
        ).status_code
        == 404
    )

    # Tenant B list/summary never leaks Tenant A rows
    list_b = client.get("/v1/analytics/unit-economics", headers=headers_b)
    assert list_b.status_code == 200
    assert list_b.json()["count"] == 0
    sum_b = client.get("/v1/analytics/unit-economics/summary", headers=headers_b)
    assert sum_b.status_code == 200
    assert sum_b.json()["overall"]["production_count"] == 0

    # Conversational agent read tools enforce the same tenant boundary
    by_name = {t.name: t for t in agent_tools.TOOLS}

    def _call_tool(tool: agent_tools.Tool, ctx: agent_tools.Context, raw_args: dict) -> dict:
        return tool.handler(ctx, tool.params.model_validate(raw_args))

    with session_scope() as db:
        ctx_a = agent_tools.Context(tenant_id=tenant_a, db=db, run_id=uuid.uuid4(), tool_use_id="tu_a")
        ctx_b = agent_tools.Context(tenant_id=tenant_b, db=db, run_id=uuid.uuid4(), tool_use_id="tu_b")
        assert _call_tool(by_name["get_unit_economics_definitions"], ctx_a, {})["schema_version"] == "unit_economics.v1"
        assert _call_tool(by_name["list_unit_economics"], ctx_a, {})["count"] == 1
        assert _call_tool(by_name["list_unit_economics"], ctx_b, {})["count"] == 0
        assert _call_tool(by_name["get_unit_economics"], ctx_a, {"record_id": record_id})["record_id"] == record_id
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc_info:
            _call_tool(by_name["get_unit_economics"], ctx_b, {"record_id": record_id})
        assert exc_info.value.status_code == 404

    # Owner can delete cleanly, then subsequent GET returns 404
    assert client.delete(f"/v1/analytics/unit-economics/{record_id}", headers=headers_a).status_code == 204
    assert client.get(f"/v1/analytics/unit-economics/{record_id}", headers=headers_a).status_code == 404
