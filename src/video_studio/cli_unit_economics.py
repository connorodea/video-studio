"""`video-studio unit-economics ...` (VS-15-012):
per-production unit economics (cost per completed video and per usable minute, flagged estimated vs reconciled),
joined to publication receipts, QA usable-minute measurements, authenticated revenue, and platform metrics.

Every subcommand calls the real HTTP API via `Client`, supports `--json` / `--format json|jsonl`,
never prompts when `--yes` / `--no-input` / non-TTY is active, and returns semantic non-zero exit codes.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

COST_STATUSES = ("reconciled", "estimated", "mixed")
QA_STATUSES = ("verified", "missing")
REVENUE_STATUSES = ("available", "unavailable")


def _failed(exc: Exception, args: argparse.Namespace) -> int:
    from video_studio import cli_output

    return cli_output.emit_error(exc, args=args)


def _usage(message: str, args: argparse.Namespace) -> int:
    from video_studio import cli_output

    cli_output.emit_usage_error(message, json_mode=cli_output.is_json(args))
    return cli_output.EXIT_USAGE


def _load_json_file(path_str: str, *, label: str) -> Any:
    path = Path(path_str)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"could not read {label} file {path_str!r}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {label} file {path_str!r}: {exc}") from exc


def _fmt_usd(val: float | None) -> str:
    return "unavailable" if val is None else f"${float(val):.4f}"


def _fmt_min(val: float | None) -> str:
    return "none (no QA)" if val is None else f"{float(val):.3f}m"


def _render_records_table(
    console,
    records: list[dict[str, Any]],
    *,
    title: str = "Production unit economics",
) -> None:
    from rich.table import Table

    t = Table(title=title)
    for col in (
        "record",
        "production",
        "receipt",
        "format",
        "total_usd",
        "cost_status",
        "$/video",
        "usable_min",
        "$/usable_min",
        "revenue",
        "feedback",
    ):
        t.add_column(col)
    for r in records:
        costs = r.get("costs") or {}
        ue = r.get("unit_economics") or {}
        denoms = ue.get("denominators") or {}
        rev = r.get("revenue") or {}
        t.add_row(
            str(r.get("record_id", "")),
            str(r.get("production_id", "")),
            str(r.get("publication_receipt_id") or "-"),
            str(r.get("video_format") or "unknown"),
            _fmt_usd(costs.get("total_usd")),
            str(costs.get("status", "")),
            _fmt_usd(ue.get("cost_per_completed_video_usd")),
            _fmt_min(denoms.get("usable_minutes")),
            _fmt_usd(ue.get("cost_per_usable_minute_usd")),
            _fmt_usd(rev.get("revenue_usd")) if rev.get("status") == "available" else "unavailable",
            "complete" if r.get("feedback_loop_complete") else "partial",
        )
    console.print(t)


def _render_record_detail(console, out: dict[str, Any]) -> None:
    from rich.table import Table

    costs = out.get("costs") or {}
    ue = out.get("unit_economics") or {}
    denoms = ue.get("denominators") or {}
    qa = out.get("qa") or {}
    rev = out.get("revenue") or {}
    pub = out.get("publication_receipt") or {}

    console.print(
        f"Unit economics [magenta]{out['record_id']}[/] for production [cyan]{out['production_id']}[/] "
        f"(receipt={out.get('publication_receipt_id') or '-'}, format={out.get('video_format')}, "
        f"total={_fmt_usd(costs.get('total_usd'))} [{costs.get('status')}], "
        f"cost/video={_fmt_usd(ue.get('cost_per_completed_video_usd'))} (n={denoms.get('completed_videos', 0)}), "
        f"cost/usable_min={_fmt_usd(ue.get('cost_per_usable_minute_usd'))} ({_fmt_min(denoms.get('usable_minutes'))}), "
        f"qa={qa.get('status')}, "
        f"revenue={_fmt_usd(rev.get('revenue_usd')) if rev.get('status') == 'available' else 'unavailable'}, "
        f"feedback_loop={'complete' if out.get('feedback_loop_complete') else 'partial'})"
    )
    if pub.get("external_video_id") or pub.get("artifact_sha256"):
        console.print(
            f"  Receipt: platform={pub.get('platform') or '-'} video={pub.get('external_video_id') or '-'} "
            f"sha256={(pub.get('artifact_sha256') or '-')[:16]} meta_v={pub.get('metadata_version') or '-'}"
        )

    by_cat = costs.get("by_category") or {}
    if by_cat:
        ct = Table(title="Cost breakdown by category")
        for col in ("category", "total_usd", "reconciled_usd", "estimated_usd", "status"):
            ct.add_column(col)
        for cat in ("job", "provider", "llm"):
            row = by_cat.get(cat) or {}
            ct.add_row(
                cat,
                _fmt_usd(row.get("total_usd")),
                _fmt_usd(row.get("reconciled_usd")),
                _fmt_usd(row.get("estimated_usd")),
                str(row.get("status", "")),
            )
        console.print(ct)


def _render_summary(console, out: dict[str, Any]) -> None:
    from rich.table import Table

    t = Table(title="Unit economics summary by format")
    for col in (
        "scope",
        "productions",
        "total_usd",
        "reconciled_usd",
        "estimated_usd",
        "completed",
        "$/video",
        "usable_min",
        "$/usable_min",
        "auth_revenue",
    ):
        t.add_column(col)

    def _add_row(label: str, bucket: dict[str, Any]) -> None:
        costs = bucket.get("costs") or {}
        denoms = bucket.get("denominators") or {}
        rev = bucket.get("revenue") or {}
        t.add_row(
            label,
            str(bucket.get("production_count", 0)),
            _fmt_usd(costs.get("total_usd")),
            _fmt_usd(costs.get("reconciled_usd")),
            _fmt_usd(costs.get("estimated_usd")),
            str(denoms.get("completed_videos", 0)),
            _fmt_usd(bucket.get("cost_per_completed_video_usd")),
            _fmt_min(denoms.get("usable_minutes")),
            _fmt_usd(bucket.get("cost_per_usable_minute_usd")),
            _fmt_usd(rev.get("total_authenticated_revenue_usd")),
        )

    _add_row("overall", out.get("overall") or {})
    for fmt, bucket in sorted((out.get("by_format") or {}).items()):
        _add_row(fmt, bucket)
    console.print(t)


def _definitions(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        out = cli._client().unit_economics_definitions()
    except ClientError as exc:
        return _failed(exc, args)

    def _render() -> None:
        con = cli._console()
        con.print(f"Unit economics schema [cyan]{out['schema_version']}[/]")
        t = Table(title="Canonical unit economics definitions")
        for col in ("metric", "unit", "formula", "description"):
            t.add_column(col)
        for name, spec in sorted((out.get("metric_definitions") or {}).items()):
            t.add_row(
                name,
                str(spec.get("unit", "")),
                str(spec.get("formula") or spec.get("policy") or ""),
                str(spec.get("description", "")),
            )
        con.print(t)

    cli_output.emit(out, _render, args=args, quiet_value=out.get("schema_version"))
    return 0


def _record(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    body: dict[str, Any] = {
        "production_id": args.production_id,
        "auto_collect_costs": not bool(args.no_auto_collect_costs),
    }
    if args.publication_receipt_id:
        body["publication_receipt_id"] = args.publication_receipt_id
    if args.director_run_id:
        body["director_run_id"] = args.director_run_id
    if args.youtube_analytics_id:
        body["youtube_analytics_record_id"] = args.youtube_analytics_id
    if args.retention_snapshot_id:
        body["retention_snapshot_id"] = args.retention_snapshot_id
    if args.video_format:
        body["video_format"] = args.video_format
    if args.completed_videos is not None:
        body["completed_videos"] = args.completed_videos

    try:
        if args.cost_items_file:
            loaded = _load_json_file(args.cost_items_file, label="cost items")
            if not isinstance(loaded, list):
                return _usage("cost items file must contain a JSON array", args)
            body["cost_items"] = loaded
        if args.final_qa_file and args.no_final_qa:
            return _usage("cannot pass both --final-qa-file and --no-final-qa", args)
        if args.final_qa_file:
            loaded = _load_json_file(args.final_qa_file, label="final QA")
            if not isinstance(loaded, dict):
                return _usage("final QA file must contain a JSON object", args)
            body["final_qa"] = loaded
        elif args.no_final_qa:
            body["final_qa"] = None
        if args.revenue_file:
            loaded = _load_json_file(args.revenue_file, label="revenue")
            if not isinstance(loaded, dict):
                return _usage("revenue file must contain a JSON object", args)
            body["revenue"] = loaded
        if args.platform_metrics_file:
            loaded = _load_json_file(args.platform_metrics_file, label="platform metrics")
            if not isinstance(loaded, dict):
                return _usage("platform metrics file must contain a JSON object", args)
            body["platform_metrics"] = loaded
    except ValueError as exc:
        return _usage(str(exc), args)

    try:
        out = cli._client().record_unit_economics(body)
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(
        out,
        lambda: _render_record_detail(cli._console(), out),
        args=args,
        quiet_value=out.get("record_id"),
    )
    return 0


def _list(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    fb_complete: bool | None = None
    if args.feedback_loop_complete:
        fb_complete = True
    try:
        out = cli._client().list_unit_economics(
            production_id=args.production_id,
            publication_receipt_id=args.publication_receipt_id,
            channel_profile_id=args.channel_profile_id,
            video_format=args.video_format,
            cost_status=args.cost_status,
            qa_status=args.qa_status,
            revenue_status=args.revenue_status,
            feedback_loop_complete=fb_complete,
            limit=args.limit,
        )
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(
        out,
        lambda: _render_records_table(cli._console(), out.get("records") or []),
        args=args,
    )
    return 0


def _summary(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        out = cli._client().unit_economics_summary(
            video_format=args.video_format,
            channel_profile_id=args.channel_profile_id,
            cost_status=args.cost_status,
        )
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(out, lambda: _render_summary(cli._console(), out), args=args)
    return 0


def _production(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        out = cli._client().get_production_unit_economics(args.production_id)
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(
        out,
        lambda: _render_records_table(
            cli._console(),
            out.get("records") or [],
            title=f"Unit economics for production {args.production_id}",
        ),
        args=args,
    )
    return 0


def _publication(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        out = cli._client().get_publication_unit_economics(args.publication_id)
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(
        out,
        lambda: _render_record_detail(cli._console(), out),
        args=args,
        quiet_value=out.get("record_id"),
    )
    return 0


def _show(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        out = cli._client().get_unit_economics(args.record_id)
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(
        out,
        lambda: _render_record_detail(cli._console(), out),
        args=args,
        quiet_value=out.get("record_id"),
    )
    return 0


def _delete(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    if not args.yes:
        return _usage("pass --yes to delete a unit economics record without prompting", args)

    try:
        cli._client().delete_unit_economics(args.record_id)
    except ClientError as exc:
        return _failed(exc, args)

    out = {"deleted": True, "record_id": args.record_id}
    cli_output.emit(
        out,
        lambda: cli._console().print(f"Deleted unit economics record [magenta]{args.record_id}[/]"),
        args=args,
        quiet_value=args.record_id,
    )
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "unit-economics",
        help="Per-production cost per video and usable minute joined to revenue and platform metrics",
    )
    psub = p.add_subparsers(dest="ue_cmd", required=True)

    df = psub.add_parser("definitions", help="Show canonical unit economics metric definitions and schema version")
    df.set_defaults(func=_definitions)

    rec = psub.add_parser(
        "record",
        help="Compute and persist unit economics for one production joined to publication receipt and metrics",
    )
    rec.add_argument("--production-id", required=True, help="production job UUID (Job.id)")
    rec.add_argument("--publication-receipt-id", help="publication receipt UUID (Publication.id)")
    rec.add_argument("--director-run-id", help="optional Agentic Director run UUID")
    rec.add_argument("--youtube-analytics-id", help="optional VS-12-007 YouTube Analytics record UUID")
    rec.add_argument("--retention-snapshot-id", help="optional VS-15-011 retention snapshot UUID")
    rec.add_argument("--video-format", dest="video_format", help="explicit video format slug (e.g. short, long_form)")
    rec.add_argument("--completed-videos", type=int, default=None, help="completed videos denominator (>= 0)")
    rec.add_argument("--cost-items-file", help="path to JSON array of recorded cost items (job|provider|llm)")
    rec.add_argument(
        "--no-auto-collect-costs",
        action="store_true",
        help="skip automatic cost collection from DB ledger/job result and use only --cost-items-file",
    )
    rec.add_argument("--final-qa-file", help="path to JSON final QA gate payload (measured duration + defects)")
    rec.add_argument(
        "--no-final-qa",
        action="store_true",
        help="explicitly record production with no final QA record (usable minutes stored as null)",
    )
    rec.add_argument("--revenue-file", help="path to JSON authenticated analytics revenue payload")
    rec.add_argument("--platform-metrics-file", help="path to JSON authorized platform metrics payload")
    rec.set_defaults(func=_record)

    ls = psub.add_parser("list", help="List stored per-production unit economics records")
    ls.add_argument("--production-id", help="filter to one production job UUID")
    ls.add_argument("--publication-receipt-id", help="filter to one publication receipt UUID")
    ls.add_argument("--channel-profile-id", help="filter to one channel profile UUID")
    ls.add_argument("--video-format", dest="video_format", help="filter by video format (e.g. short, long_form)")
    ls.add_argument("--cost-status", choices=COST_STATUSES, help="filter by reconciled, estimated, or mixed")
    ls.add_argument("--qa-status", choices=QA_STATUSES, help="filter by verified or missing final QA")
    ls.add_argument("--revenue-status", choices=REVENUE_STATUSES, help="filter by available or unavailable revenue")
    ls.add_argument(
        "--feedback-loop-complete",
        action="store_true",
        help="only show productions with complete cost + format + receipt + platform metrics join",
    )
    ls.add_argument("--limit", type=int, default=100, help="maximum records to return (1-500)")
    ls.set_defaults(func=_list)

    sm = psub.add_parser("summary", help="Show format-separated unit economics rollups with denominators")
    sm.add_argument("--video-format", dest="video_format", help="optional video format filter")
    sm.add_argument("--channel-profile-id", help="optional channel profile UUID filter")
    sm.add_argument("--cost-status", choices=COST_STATUSES, help="optional cost status filter")
    sm.set_defaults(func=_summary)

    pr = psub.add_parser("production", help="Show unit economics records linked to one production job")
    pr.add_argument("production_id", help="production job UUID")
    pr.set_defaults(func=_production)

    pb = psub.add_parser("publication", help="Show unit economics record joined to one publication receipt")
    pb.add_argument("publication_id", help="publication receipt UUID")
    pb.set_defaults(func=_publication)

    sh = psub.add_parser("show", help="Show one stored unit economics record by ID")
    sh.add_argument("record_id", help="unit economics record UUID")
    sh.set_defaults(func=_show)

    dl = psub.add_parser("delete", help="Delete one stored unit economics record (requires --yes)")
    dl.add_argument("record_id", help="unit economics record UUID")
    dl.add_argument("--yes", action="store_true", help="confirm deletion without prompting")
    dl.set_defaults(func=_delete)
