"""`video-studio sources`: approved research sources, claim-to-source verification, and originality checks (VS-12-005).

Every command calls the real HTTP API via `Client`, supports `--json` (one valid JSON document on
stdout, nothing else), never prompts when `--yes` / `--no-input` / `--json` / non-TTY is active,
and exits with a semantic non-zero code on error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _confirm_delete(prompt: str, args: argparse.Namespace) -> bool:
    from video_studio import cli_output

    if getattr(args, "yes", False) or cli_output.is_machine_output(args) or cli_output.is_no_input(args):
        return True
    if not sys.stdin.isatty():
        return True
    answer = input(f"{prompt} [y/N] ").strip().lower()
    return answer in ("y", "yes")


def _load_json_payload(raw_json: str | None, file_path: str | None, label: str) -> Any:
    if raw_json is not None:
        try:
            return json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON in {label}: {exc}") from exc
    if file_path is not None:
        if file_path == "-":
            text = sys.stdin.read()
        else:
            p = Path(file_path).expanduser()
            if not p.is_file():
                raise FileNotFoundError(f"{label} file not found: {p}")
            text = p.read_text(encoding="utf-8")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON in {label} ({file_path}): {exc}") from exc
    return None


def _fetch(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output

    data = cli._client().fetch_research_sources(
        args.url,
        kind=args.kind,
        allowed_domains=args.allow_domain or None,
        channel_id=args.channel,
        source_id=args.source_id,
        max_bytes=args.max_bytes,
        max_redirects=args.max_redirects,
        timeout_s=args.timeout_s,
        max_entries=args.max_entries,
    )

    def _human() -> None:
        from rich.table import Table

        sources = data.get("sources") or []
        t = Table(title=f"Fetched {data.get('count', len(sources))} {data.get('kind', args.kind)} source(s)")
        for col in ("source_id", "kind", "title", "sha256", "fetched_at"):
            t.add_column(col)
        for src in sources:
            t.add_row(
                str(src.get("source_id", "")),
                str(src.get("kind", "")),
                str(src.get("title", ""))[:60],
                str(src.get("content_sha256", ""))[:12],
                str(src.get("fetched_at", "")),
            )
        cli._console().print(t)

    first_id = str((data.get("sources") or [{}])[0].get("source_id", ""))
    cli_output.emit(data, _human, args=args, quiet_value=first_id)
    return cli_output.EXIT_OK


def _list(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output

    rows = cli._client().list_research_sources(
        channel_id=args.channel,
        kind=args.kind,
        limit=args.limit,
        offset=args.offset,
    )
    cli_output.emit_table(
        rows,
        ("source_id", "kind", "title", "sha256", "fetched_at"),
        lambda s: (
            str(s.get("source_id", "")),
            str(s.get("kind", "")),
            str(s.get("title", ""))[:60],
            str(s.get("content_sha256", ""))[:12],
            str(s.get("fetched_at", "")),
        ),
        title="Stored research sources",
        empty_message=(
            "No research sources stored yet; fetch one with `video-studio sources fetch URL --allow-domain DOMAIN`."
        ),
        id_key="source_id",
        args=args,
        raw_data=rows,
    )
    return cli_output.EXIT_OK


def _show(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli, cli_output

    item = cli._client().get_research_source(args.source_ref)

    def _human() -> None:
        t = Table(title=f"Research Source {item.get('source_id', args.source_ref)}", show_header=False)
        t.add_column("field", style="bold")
        t.add_column("value")
        for key in (
            "id",
            "source_id",
            "kind",
            "url",
            "title",
            "content_sha256",
            "fetched_at",
            "published_at",
            "body_length",
            "channel_profile_id",
        ):
            val = item.get(key)
            if val is not None:
                t.add_row(key, str(val))
        cli._console().print(t)
        if item.get("body"):
            cli._console().print(f"\n{item['body'][:500]}")

    cli_output.emit(item, _human, args=args, quiet_value=str(item.get("source_id", "")))
    return cli_output.EXIT_OK


def _delete(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output

    if not _confirm_delete(f"Delete research source {args.source_ref}?", args):
        return cli_output.emit_error(ValueError("aborted"), args=args, code="aborted", exit_code=cli_output.EXIT_ERROR)
    data = cli._client().delete_research_source(args.source_ref)
    cli_output.emit(
        data,
        lambda: cli_output.emit_success(f"Deleted research source {args.source_ref}", args=args),
        args=args,
        quiet_value=str(args.source_ref),
    )
    return cli_output.EXIT_OK


def _verify_claims(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli, cli_output

    try:
        claims = _load_json_payload(args.claims_json, args.claims_file, "claims")
        if not isinstance(claims, list) or not claims:
            raise ValueError("claims must be a non-empty JSON array of claim objects")
        sources = _load_json_payload(None, args.sources_file, "sources") if args.sources_file else None
        if sources is not None and not isinstance(sources, list):
            raise ValueError("sources must be a JSON array of source objects")
    except (FileNotFoundError, ValueError) as exc:
        code = "file_not_found" if isinstance(exc, FileNotFoundError) else "validation_error"
        return cli_output.emit_error(exc, args=args, code=code, exit_code=cli_output.EXIT_VALIDATION)

    data = cli._client().verify_research_claims(
        claims,
        source_ids=args.source_id or None,
        sources=sources,
        strict=args.strict,
    )

    def _human() -> None:
        status_label = "PASS" if data.get("passed") else "FAIL"
        cli._console().print(
            f"Claim verification: [bold]{status_label}[/] "
            f"({data.get('verified_count', 0)} verified, {data.get('rejected_count', 0)} rejected)"
        )
        if data.get("verified_links"):
            t = Table(title="Verified claims")
            for col in ("source_id", "claim", "sha256", "retrieved_at"):
                t.add_column(col)
            for link in data["verified_links"]:
                t.add_row(
                    str(link.get("source_id", "")),
                    str(link.get("claim_text", ""))[:60],
                    str(link.get("content_sha256", ""))[:12],
                    str(link.get("retrieved_at", "")),
                )
            cli._console().print(t)
        if data.get("rejected_claims"):
            t = Table(title="Rejected claims")
            for col in ("source_id", "claim", "reason"):
                t.add_column(col)
            for rej in data["rejected_claims"]:
                t.add_row(
                    str(rej.get("source_id", "") or "<uncited>"),
                    str(rej.get("claim_text", ""))[:50],
                    str(rej.get("reason", "")),
                )
            cli._console().print(t)

    cli_output.emit(data, _human, args=args, quiet_value="pass" if data.get("passed") else "fail")
    if args.strict and not data.get("passed"):
        return cli_output.EXIT_VALIDATION
    return cli_output.EXIT_OK


def _check_originality(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli, cli_output

    try:
        if args.script_file:
            p = Path(args.script_file).expanduser()
            if not p.is_file():
                raise FileNotFoundError(f"script file not found: {p}")
            script_body = p.read_text(encoding="utf-8")
        else:
            script_body = args.script or ""
        if not script_body.strip():
            raise ValueError("script text must not be empty")
        history = _load_json_payload(None, args.history_file, "history") if args.history_file else None
        if history is not None and not isinstance(history, list):
            raise ValueError("history must be a JSON array")
        sources = _load_json_payload(None, args.sources_file, "sources") if args.sources_file else None
        if sources is not None and not isinstance(sources, list):
            raise ValueError("sources must be a JSON array")
    except (FileNotFoundError, ValueError) as exc:
        code = "file_not_found" if isinstance(exc, FileNotFoundError) else "validation_error"
        return cli_output.emit_error(exc, args=args, code=code, exit_code=cli_output.EXIT_VALIDATION)

    thresholds: dict[str, object] = {}
    if args.max_script_similarity is not None:
        thresholds["max_script_similarity"] = args.max_script_similarity
    if args.max_title_similarity is not None:
        thresholds["max_title_similarity"] = args.max_title_similarity
    if args.max_hook_similarity is not None:
        thresholds["max_hook_similarity"] = args.max_hook_similarity
    if args.max_claim_overlap is not None:
        thresholds["max_claim_overlap_ratio"] = args.max_claim_overlap
    if args.max_source_containment is not None:
        thresholds["max_source_containment"] = args.max_source_containment

    data = cli._client().check_research_originality(
        title=args.title,
        hook=args.hook,
        script_body=script_body,
        claims=args.claim or None,
        channel_id=args.channel,
        history_limit=args.history_limit,
        history=history,
        source_ids=args.source_id or None,
        sources=sources,
        thresholds=thresholds or None,
        strict=args.strict,
    )

    def _human() -> None:
        status_label = "PASS" if data.get("passed") else "FAIL"
        t = Table(title=f"Originality check: {status_label}", show_header=False)
        t.add_column("metric", style="bold")
        t.add_column("value")
        t.add_row("max_title_similarity", f"{data.get('max_title_similarity', 0.0):.4f}")
        t.add_row("max_hook_similarity", f"{data.get('max_hook_similarity', 0.0):.4f}")
        t.add_row("max_script_similarity", f"{data.get('max_script_similarity', 0.0):.4f}")
        t.add_row("max_source_containment", f"{data.get('max_source_containment', 0.0):.4f}")
        t.add_row("history_checked_count", str(data.get("history_checked_count", 0)))
        t.add_row("sources_checked_count", str(data.get("sources_checked_count", 0)))
        if data.get("matched_video_ids"):
            t.add_row("matched_video_ids", ", ".join(data["matched_video_ids"]))
        cli._console().print(t)
        for reason in data.get("reasons") or []:
            cli._console().print(f"  - {reason}")

    cli_output.emit(data, _human, args=args, quiet_value="pass" if data.get("passed") else "fail")
    if args.strict and not data.get("passed"):
        return cli_output.EXIT_VALIDATION
    return cli_output.EXIT_OK


def register(sub: argparse._SubParsersAction) -> None:
    from video_studio.cli import subcommands

    g = subcommands(
        sub,
        "sources",
        help="Approved research sources, claim-to-source verification, and originality checks",
    )

    p = g.add_parser("fetch", help="Fetch an approved web page or RSS/Atom feed with SSRF/size/redirect/timeout limits")
    p.add_argument("url", help="Public HTTPS URL of the web page or RSS/Atom feed")
    p.add_argument("--kind", default="web_page", choices=("web_page", "feed"), help="Source type (default: web_page)")
    p.add_argument(
        "--allow-domain",
        action="append",
        default=[],
        metavar="DOMAIN",
        help="Approved domain or parent domain (repeatable; may also be inherited from --channel)",
    )
    p.add_argument("--channel", metavar="CHANNEL_ID", help="Channel profile UUID to inherit research_sources allowlist")
    p.add_argument("--source-id", metavar="ID", help="Custom source_id for a single web_page fetch")
    p.add_argument("--max-bytes", type=int, help="Maximum response size in bytes (1024..10000000)")
    p.add_argument("--max-redirects", type=int, help="Maximum redirect hops (0..5)")
    p.add_argument("--timeout-s", type=float, help="Per-request timeout in seconds (0..60)")
    p.add_argument("--max-entries", type=int, help="Maximum feed entries to import (1..100)")
    p.add_argument("--json", action="store_true", help="Output raw JSON")
    p.set_defaults(func=_fetch)

    p = g.add_parser("list", help="List stored tenant research sources")
    p.add_argument("--channel", metavar="CHANNEL_ID", help="Filter by channel profile UUID")
    p.add_argument("--kind", choices=("web_page", "feed_entry"), help="Filter by source kind")
    p.add_argument("--limit", type=int, default=50, help="Maximum sources to return (1..200)")
    p.add_argument("--offset", type=int, default=0, help="Pagination offset")
    p.add_argument("--json", action="store_true", help="Output raw JSON")
    p.set_defaults(func=_list)

    p = g.add_parser("show", help="Show a stored research source with checksum, retrieval time, and body")
    p.add_argument("source_ref", metavar="SOURCE_ID", help="Stored source UUID or source_id")
    p.add_argument("--json", action="store_true", help="Output raw JSON")
    p.set_defaults(func=_show)

    p = g.add_parser("delete", help="Delete a stored research source")
    p.add_argument("source_ref", metavar="SOURCE_ID", help="Stored source UUID or source_id")
    p.add_argument("--yes", "-y", action="store_true", help="Skip confirmation prompt")
    p.add_argument("--json", action="store_true", help="Output raw JSON")
    p.set_defaults(func=_delete)

    p = g.add_parser("verify-claims", help="Verify claim-to-source links with excerpts, checksums, and retrieval time")
    src_grp = p.add_mutually_exclusive_group(required=True)
    src_grp.add_argument("--claims-file", metavar="FILE", help="Path to JSON array of claim inputs (or - for stdin)")
    src_grp.add_argument("--claims-json", metavar="JSON", help="Inline JSON array of claim inputs")
    p.add_argument("--source-id", action="append", default=[], metavar="ID", help="Stored source_id to verify against")
    p.add_argument("--sources-file", metavar="FILE", help="Optional JSON array of inline source documents")
    p.add_argument("--strict", action="store_true", help="Reject with HTTP 422 / exit 7 if any claim is unsupported")
    p.add_argument("--json", action="store_true", help="Output raw JSON")
    p.set_defaults(func=_verify_claims)

    p = g.add_parser(
        "check-originality", help="Check a candidate script for channel history repetition and source copying"
    )
    p.add_argument("--title", required=True, help="Candidate video title")
    p.add_argument("--hook", default="", help="Candidate opening hook")
    body_grp = p.add_mutually_exclusive_group(required=True)
    body_grp.add_argument("--script", help="Inline candidate script body text")
    body_grp.add_argument("--script-file", metavar="FILE", help="Path to candidate script text file")
    p.add_argument("--claim", action="append", default=[], help="Factual claim in candidate script (repeatable)")
    p.add_argument(
        "--channel", metavar="CHANNEL_ID", help="Channel profile UUID to compare against channel job history"
    )
    p.add_argument("--history-limit", type=int, help="Max historical channel jobs to inspect (1..500)")
    p.add_argument("--history-file", metavar="FILE", help="Optional JSON array of ChannelHistoryEntry objects")
    p.add_argument(
        "--source-id", action="append", default=[], metavar="ID", help="Stored source_id for verbatim copy guard"
    )
    p.add_argument("--sources-file", metavar="FILE", help="Optional JSON array of inline source documents")
    p.add_argument("--max-script-similarity", type=float, help="Ceiling for script shingle similarity (0..1)")
    p.add_argument("--max-title-similarity", type=float, help="Ceiling for title similarity (0..1)")
    p.add_argument("--max-hook-similarity", type=float, help="Ceiling for hook similarity (0..1)")
    p.add_argument("--max-claim-overlap", type=float, help="Ceiling for claim overlap ratio (0..1)")
    p.add_argument("--max-source-containment", type=float, help="Ceiling for verbatim source containment (0..1)")
    p.add_argument("--strict", action="store_true", help="Reject with HTTP 422 / exit 7 if repetition is detected")
    p.add_argument("--json", action="store_true", help="Output raw JSON")
    p.set_defaults(func=_check_originality)
