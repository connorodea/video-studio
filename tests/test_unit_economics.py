"""Unit tests for VS-15-012 unit economics core calculations (no DB required).

Covers:
- Exact microdollar cost aggregation across job, provider, and LLM categories with estimated/reconciled flags.
- Usable minutes from FinalQA measured duration minus merged defect intervals, and missing-QA -> None.
- Strict authenticated-only revenue validation (no estimated/inferred/RPM/CPM revenue).
- Offline feedback-loop fixture receipt math.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from video_studio import unit_economics as ue


def test_aggregate_costs_sums_job_provider_llm_with_estimated_and_reconciled_flags():
    breakdown = ue.aggregate_costs(
        [
            {"category": "job", "source": "compute", "status": "estimated", "amount_usd": 0.015},
            {"category": "provider", "source": "fish", "status": "reconciled", "amount_usd": 0.125},
            {"category": "provider", "source": "replicate", "status": "estimated", "amount_usd": 0.06},
            {"category": "llm", "source": "openrouter", "status": "reconciled", "amount_usd": 0.30},
        ]
    )
    assert breakdown.job.total_micros == 15_000
    assert breakdown.job.estimated_micros == 15_000
    assert breakdown.job.reconciled_micros == 0
    assert breakdown.job.status == "estimated"

    assert breakdown.provider.total_micros == 185_000
    assert breakdown.provider.reconciled_micros == 125_000
    assert breakdown.provider.estimated_micros == 60_000
    assert breakdown.provider.status == "mixed"

    assert breakdown.llm.total_micros == 300_000
    assert breakdown.llm.reconciled_micros == 300_000
    assert breakdown.llm.estimated_micros == 0
    assert breakdown.llm.status == "reconciled"

    assert breakdown.total_micros == 500_000
    assert breakdown.reconciled_micros == 425_000
    assert breakdown.estimated_micros == 75_000
    assert breakdown.total_usd == pytest.approx(0.50)
    assert breakdown.reconciled_usd == pytest.approx(0.425)
    assert breakdown.estimated_usd == pytest.approx(0.075)
    assert breakdown.status == "mixed"


def test_aggregate_costs_all_reconciled_and_all_estimated_statuses():
    rec = ue.aggregate_costs([{"category": "llm", "status": "reconciled", "amount_usd": 0.2}])
    assert rec.status == "reconciled"
    assert rec.llm.status == "reconciled"

    est = ue.aggregate_costs([{"category": "job", "status": "estimated", "amount_usd": 0.1}])
    assert est.status == "estimated"
    assert est.job.status == "estimated"


@pytest.mark.parametrize(
    "bad_item",
    [
        {"category": "other", "status": "reconciled", "amount_usd": 0.1},
        {"category": "llm", "status": "unknown", "amount_usd": 0.1},
        {"category": "llm", "status": "reconciled", "amount_usd": -0.01},
        {"category": "llm", "status": "reconciled", "amount_usd": float("nan")},
        {"category": "llm", "status": "reconciled", "amount_usd": True},
        {"category": "llm", "status": "reconciled"},
    ],
)
def test_parse_cost_item_rejects_invalid_inputs(bad_item):
    with pytest.raises(ue.UnitEconomicsValidationError):
        ue.parse_cost_item(bad_item)


def test_compute_usable_minutes_subtracts_merged_defects_from_measured_duration():
    qa = ue.compute_usable_minutes(
        {
            "source": "director_final_qa",
            "passed": True,
            "media": {
                "duration_s": 120.0,
                # 2.0s black (> 0.5s defect), 0.3s black (below 0.5s threshold -> not defect)
                "black": [{"start_s": 10.0, "end_s": 12.0}, {"start_s": 20.0, "end_s": 20.3}],
                # 4.0s frozen overlapping black at 11.0..12.0 -> merged span is 10.0..15.0 (5.0s, not 6.0s!)
                "frozen": [{"start_s": 11.0, "end_s": 15.0}, {"start_s": 50.0, "end_s": 51.0}],
                # 2.5s silent (>= 2.0s defect)
                "silent": [{"start_s": 80.0, "end_s": 82.5}],
            },
            "defect_spans": [{"kind": "caption_overlap", "start_s": 90.0, "end_s": 91.5, "reason": "overlap"}],
        }
    )
    assert qa.qa_status == "verified"
    assert qa.measured_duration_s == pytest.approx(120.0)
    # Merged defects: [10..15] = 5.0s, [80..82.5] = 2.5s, [90..91.5] = 1.5s => 9.0s total
    assert qa.defect_duration_s == pytest.approx(9.0)
    assert qa.usable_duration_s == pytest.approx(111.0)
    assert qa.usable_minutes == pytest.approx(1.85)
    assert qa.qa_record is not None
    assert len(qa.qa_record["merged_defect_intervals"]) == 3


def test_compute_usable_minutes_missing_final_qa_has_no_usable_minutes():
    qa = ue.compute_usable_minutes(None)
    assert qa.qa_status == "missing"
    assert qa.measured_duration_s is None
    assert qa.defect_duration_s is None
    assert qa.usable_duration_s is None
    assert qa.usable_minutes is None
    assert qa.qa_record is None


def test_compute_usable_minutes_clamps_full_defect_video_to_zero():
    qa = ue.compute_usable_minutes(
        {
            "measured_duration_s": 30.0,
            "defect_spans": [{"kind": "black", "start_s": 0.0, "end_s": 40.0}],
        }
    )
    assert qa.qa_status == "verified"
    assert qa.defect_duration_s == pytest.approx(30.0)
    assert qa.usable_duration_s == pytest.approx(0.0)
    assert qa.usable_minutes == pytest.approx(0.0)


@pytest.mark.parametrize(
    "bad_qa",
    [
        {"passed": True},  # missing measured duration
        {"measured_duration_s": 0.0},
        {"measured_duration_s": -10.0},
        {"measured_duration_s": 60.0, "defect_spans": [{"start_s": 10.0, "end_s": 5.0}]},
        {"measured_duration_s": 60.0, "defect_spans": [{"start_s": 0.0, "end_s": 5.0}], "defect_duration_s": 10.0},
    ],
)
def test_compute_usable_minutes_rejects_malformed_qa(bad_qa):
    with pytest.raises(ue.UnitEconomicsValidationError):
        ue.compute_usable_minutes(bad_qa)


def test_normalize_revenue_accepts_only_authenticated_analytics_source():
    retrieved = datetime(2026, 12, 14, 18, 0, tzinfo=UTC)
    ok = ue.normalize_revenue(
        {
            "authenticated": True,
            "source": "youtube_analytics_api",
            "revenue_usd": 12.345678,
            "currency": "usd",
            "retrieved_at": retrieved.isoformat(),
            "period_start": "2026-12-01",
            "period_end": "2026-12-14",
        }
    )
    assert ok.status == "available"
    assert ok.authenticated is True
    assert ok.revenue_micros == 12_345_678
    assert ok.revenue_usd == pytest.approx(12.345678)
    assert ok.currency == "USD"
    assert ok.source == "youtube_analytics_api"
    assert ok.retrieved_at == retrieved


def test_normalize_revenue_stores_unavailable_when_absent():
    for payload in (None, {}, {"authenticated": True, "source": "youtube_analytics_api", "revenue_usd": None}):
        rev = ue.normalize_revenue(payload)
        assert rev.status == "unavailable"
        assert rev.authenticated is False
        assert rev.revenue_usd is None
        assert rev.revenue_micros is None


@pytest.mark.parametrize(
    "bad_rev",
    [
        # Unauthenticated revenue rejected
        {
            "authenticated": False,
            "source": "youtube_analytics_api",
            "revenue_usd": 5.0,
            "retrieved_at": "2026-12-14T18:00:00+00:00",
        },
        {"source": "youtube_analytics_api", "revenue_usd": 5.0, "retrieved_at": "2026-12-14T18:00:00+00:00"},
        # Estimated / inferred / RPM / CPM fields rejected
        {
            "authenticated": True,
            "source": "youtube_analytics_api",
            "rpm": 4.5,
            "revenue_usd": 5.0,
            "retrieved_at": "2026-12-14T18:00:00+00:00",
        },
        {"authenticated": True, "source": "youtube_analytics_api", "estimated_revenue_usd": 5.0},
        {
            "authenticated": True,
            "source": "estimated_rpm_model",
            "revenue_usd": 5.0,
            "retrieved_at": "2026-12-14T18:00:00+00:00",
        },
        # Missing timestamp or naive timestamp or negative revenue
        {"authenticated": True, "source": "youtube_analytics_api", "revenue_usd": 5.0},
        {
            "authenticated": True,
            "source": "youtube_analytics_api",
            "revenue_usd": 5.0,
            "retrieved_at": "2026-12-14T18:00:00",
        },
        {
            "authenticated": True,
            "source": "youtube_analytics_api",
            "revenue_usd": -1.0,
            "retrieved_at": "2026-12-14T18:00:00+00:00",
        },
    ],
)
def test_normalize_revenue_rejects_unauthenticated_or_estimated_revenue(bad_rev):
    with pytest.raises(ue.UnitEconomicsValidationError):
        ue.normalize_revenue(bad_rev)


def test_offline_feedback_loop_fixture_is_self_consistent():
    prod_id = uuid.uuid4()
    pub_id = uuid.uuid4()
    fx = ue.build_offline_feedback_loop_fixture(production_id=prod_id, publication_receipt_id=pub_id)
    costs = ue.aggregate_costs(fx["cost_items"])
    qa = ue.compute_usable_minutes(fx["final_qa"])
    rev = ue.normalize_revenue(fx["revenue"])

    # 0.02 + 0.18 + 0.25 = 0.45 USD
    assert costs.total_usd == pytest.approx(0.45)
    assert costs.reconciled_usd == pytest.approx(0.43)
    assert costs.estimated_usd == pytest.approx(0.02)
    assert costs.status == "mixed"
    # 186s - (2s black + 4s frozen) = 180s = 3.0 usable minutes => $0.15/usable minute
    assert qa.usable_duration_s == pytest.approx(180.0)
    assert qa.usable_minutes == pytest.approx(3.0)
    assert round(costs.total_usd / qa.usable_minutes, 6) == pytest.approx(0.15)
    assert rev.status == "available"
    assert rev.revenue_usd == pytest.approx(18.45)
