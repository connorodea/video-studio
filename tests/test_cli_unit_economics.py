"""CLI unit tests for `video-studio unit-economics ...` (VS-15-012) using mocked HTTP Client."""

# ruff: noqa: F811

from __future__ import annotations

import json
from pathlib import Path

from tests.test_cli_more import FakeClient, _out, console, no_ffmpeg, use_client  # noqa: F401
from video_studio import cli, cli_output
from video_studio.client import ClientError

PROD_ID = "11111111-1111-4111-8111-111111111111"
PUB_ID = "22222222-2222-4222-8222-222222222222"
REC_ID = "55555555-5555-4555-8555-555555555555"

RECORD_RESP = {
    "record_id": REC_ID,
    "tenant_id": "99999999-9999-4999-8999-999999999999",
    "production_id": PROD_ID,
    "job_id": PROD_ID,
    "publication_receipt_id": PUB_ID,
    "director_run_id": None,
    "channel_profile_id": None,
    "youtube_analytics_record_id": None,
    "retention_snapshot_id": None,
    "publication_receipt": {
        "publication_receipt_id": PUB_ID,
        "platform": "youtube",
        "external_video_id": "yt_fixture_001",
        "artifact_sha256": "a" * 64,
        "metadata_version": 2,
    },
    "format": {"video_format": "long_form", "metadata": {"template": "landscape-explainer"}},
    "video_format": "long_form",
    "costs": {
        "total_usd": 0.45,
        "reconciled_usd": 0.38,
        "estimated_usd": 0.07,
        "total_micros": 450_000,
        "reconciled_micros": 380_000,
        "estimated_micros": 70_000,
        "status": "mixed",
        "by_category": {
            "job": {"total_usd": 0.02, "reconciled_usd": 0.0, "estimated_usd": 0.02, "status": "estimated"},
            "provider": {"total_usd": 0.18, "reconciled_usd": 0.18, "estimated_usd": 0.0, "status": "reconciled"},
            "llm": {"total_usd": 0.25, "reconciled_usd": 0.20, "estimated_usd": 0.05, "status": "mixed"},
        },
        "items": [],
    },
    "unit_economics": {
        "cost_per_completed_video_usd": 0.45,
        "cost_per_usable_minute_usd": 0.15,
        "denominators": {
            "completed_videos": 1,
            "measured_duration_s": 186.0,
            "defect_duration_s": 6.0,
            "usable_duration_s": 180.0,
            "usable_minutes": 3.0,
        },
    },
    "qa": {
        "status": "verified",
        "measured_duration_s": 186.0,
        "defect_duration_s": 6.0,
        "usable_duration_s": 180.0,
        "usable_minutes": 3.0,
        "record": {"source": "director_final_qa"},
    },
    "revenue": {
        "status": "available",
        "authenticated": True,
        "revenue_usd": 18.45,
        "revenue_micros": 18_450_000,
        "currency": "USD",
        "source": "youtube_analytics_api",
        "retrieved_at": "2026-12-14T18:00:00+00:00",
        "period_start": "2026-12-01",
        "period_end": "2026-12-14",
        "net_margin_usd": 18.0,
        "roi_ratio": 40.0,
    },
    "platform_metrics": {"views": 14250},
    "feedback_loop_complete": True,
    "schema_version": "unit_economics.v1",
    "metric_definitions": {},
    "computed_at": "2026-12-14T18:00:00+00:00",
    "created_at": "2026-12-14T18:00:00+00:00",
    "updated_at": "2026-12-14T18:00:00+00:00",
}

DEFS_RESP = {
    "schema_version": "unit_economics.v1",
    "cost_categories": ["job", "provider", "llm"],
    "cost_item_statuses": ["estimated", "reconciled"],
    "qa_statuses": ["verified", "missing"],
    "revenue_statuses": ["available", "unavailable"],
    "metric_definitions": {
        "cost_per_usable_minute_usd": {
            "unit": "USD/minute",
            "formula": "total_cost_usd / usable_minutes_denominator",
            "description": "Unit cost per QA-verified usable minute.",
        }
    },
}

SUMMARY_RESP = {
    "tenant_id": "99999999-9999-4999-8999-999999999999",
    "overall": {
        "production_count": 1,
        "feedback_loop_complete_count": 1,
        "costs": {"total_usd": 0.45, "reconciled_usd": 0.38, "estimated_usd": 0.07},
        "denominators": {"completed_videos": 1, "usable_minutes": 3.0},
        "cost_per_completed_video_usd": 0.45,
        "cost_per_usable_minute_usd": 0.15,
        "revenue": {
            "available_count": 1,
            "unavailable_count": 0,
            "total_authenticated_revenue_usd": 18.45,
            "status": "available",
        },
    },
    "by_format": {
        "long_form": {
            "production_count": 1,
            "costs": {"total_usd": 0.45, "reconciled_usd": 0.38, "estimated_usd": 0.07},
            "denominators": {"completed_videos": 1, "usable_minutes": 3.0},
            "cost_per_completed_video_usd": 0.45,
            "cost_per_usable_minute_usd": 0.15,
            "revenue": {"total_authenticated_revenue_usd": 18.45},
        }
    },
    "schema_version": "unit_economics.v1",
    "metric_definitions": {},
}


def test_unit_economics_definitions_json_and_table(use_client, console, capsys):
    use_client(FakeClient(unit_economics_definitions=DEFS_RESP))
    assert cli.main(["unit-economics", "definitions", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == "unit_economics.v1"

    assert cli.main(["unit-economics", "definitions"]) == 0
    assert "unit_economics.v1" in _out(console)


def test_unit_economics_record_files_and_flags(tmp_path: Path, use_client, console, capsys):
    costs_file = tmp_path / "costs.json"
    costs_file.write_text(json.dumps([{"category": "job", "status": "estimated", "amount_usd": 0.02}]))
    qa_file = tmp_path / "qa.json"
    qa_file.write_text(json.dumps({"measured_duration_s": 186.0, "defect_spans": [{"start_s": 0.0, "end_s": 6.0}]}))
    rev_file = tmp_path / "rev.json"
    rev_file.write_text(
        json.dumps(
            {
                "authenticated": True,
                "source": "youtube_analytics_api",
                "revenue_usd": 18.45,
                "retrieved_at": "2026-12-14T18:00:00+00:00",
            }
        )
    )
    metrics_file = tmp_path / "metrics.json"
    metrics_file.write_text(json.dumps({"views": 14250}))

    fake = use_client(FakeClient(record_unit_economics=RECORD_RESP))
    rc = cli.main(
        [
            "unit-economics",
            "record",
            "--production-id",
            PROD_ID,
            "--publication-receipt-id",
            PUB_ID,
            "--video-format",
            "long_form",
            "--completed-videos",
            "1",
            "--cost-items-file",
            str(costs_file),
            "--final-qa-file",
            str(qa_file),
            "--revenue-file",
            str(rev_file),
            "--platform-metrics-file",
            str(metrics_file),
            "--no-auto-collect-costs",
            "--json",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["record_id"] == REC_ID
    method, args, _ = fake.calls[-1]
    assert method == "record_unit_economics"
    sent = args[0]
    assert sent["production_id"] == PROD_ID
    assert sent["publication_receipt_id"] == PUB_ID
    assert sent["auto_collect_costs"] is False
    assert sent["revenue"]["authenticated"] is True
    assert sent["platform_metrics"]["views"] == 14250

    # Conflicting QA flags return EXIT_USAGE
    assert (
        cli.main(
            [
                "unit-economics",
                "record",
                "--production-id",
                PROD_ID,
                "--final-qa-file",
                str(qa_file),
                "--no-final-qa",
                "--json",
            ]
        )
        == cli_output.EXIT_USAGE
    )


def test_unit_economics_list_summary_show_production_publication_and_delete(use_client, console, capsys):
    use_client(
        FakeClient(
            list_unit_economics={
                "count": 1,
                "records": [RECORD_RESP],
                "summary": SUMMARY_RESP,
                "schema_version": "unit_economics.v1",
            },
            unit_economics_summary=SUMMARY_RESP,
            get_unit_economics=RECORD_RESP,
            get_production_unit_economics={
                "production_id": PROD_ID,
                "count": 1,
                "records": [RECORD_RESP],
                "summary": SUMMARY_RESP,
                "schema_version": "unit_economics.v1",
            },
            get_publication_unit_economics=RECORD_RESP,
            delete_unit_economics=None,
        )
    )
    assert (
        cli.main(["unit-economics", "list", "--video-format", "long_form", "--feedback-loop-complete", "--json"]) == 0
    )
    assert json.loads(capsys.readouterr().out)["count"] == 1
    assert cli.main(["unit-economics", "list"]) == 0
    assert REC_ID in _out(console)
    capsys.readouterr()

    assert cli.main(["unit-economics", "summary", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["overall"]["production_count"] == 1
    assert cli.main(["unit-economics", "summary"]) == 0
    assert "long_form" in _out(console)
    capsys.readouterr()

    assert cli.main(["unit-economics", "show", REC_ID, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["record_id"] == REC_ID
    assert cli.main(["unit-economics", "show", REC_ID]) == 0
    assert "Cost breakdown" in _out(console)
    capsys.readouterr()

    assert cli.main(["unit-economics", "production", PROD_ID, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["production_id"] == PROD_ID

    assert cli.main(["unit-economics", "publication", PUB_ID, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["publication_receipt_id"] == PUB_ID

    # Delete requires --yes
    assert cli.main(["unit-economics", "delete", REC_ID, "--json"]) == cli_output.EXIT_USAGE
    assert cli.main(["unit-economics", "delete", REC_ID, "--yes", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"deleted": True, "record_id": REC_ID}


def test_unit_economics_errors_map_to_semantic_exit_codes(use_client, capsys):
    use_client(FakeClient(get_unit_economics=ClientError("not found", status=404)))
    assert cli.main(["unit-economics", "show", REC_ID, "--json"]) == cli_output.EXIT_NOT_FOUND
    err = json.loads(capsys.readouterr().err)
    assert err["status"] == 404
    assert err["exitCode"] == cli_output.EXIT_NOT_FOUND
