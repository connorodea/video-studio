"""`video-studio film-manifest ...` (VS-15-009):
immutable, versioned FilmManifest (persistent Film State) with locked character sheet, location,
prop, wardrobe, and start/end anchor frame references.

Every subcommand calls the real HTTP API via `Client`, supports `--json` / `--format json|jsonl`,
never prompts when `--yes` / `--no-input` / non-TTY is active, and exits non-zero on error.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
from typing import Any

CATEGORIES = ("character_sheet", "location", "prop", "wardrobe", "anchor_frame")
RIGHTS_BASES = ("original", "licensed", "public_domain", "customer-owned", "cleared-commercial-license")
TIERS = ("draft", "final")


def _failed(exc: Exception, args: argparse.Namespace) -> int:
    from video_studio import cli_output

    return cli_output.emit_error(exc, args=args)


def _usage(message: str, args: argparse.Namespace) -> int:
    from video_studio import cli_output

    cli_output.emit_usage_error(message, json_mode=cli_output.is_json(args))
    return cli_output.EXIT_USAGE


def _load_json_file(path_str: str, *, label: str) -> Any:
    path = Path(path_str).expanduser()
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"could not read {label} file {path_str!r}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {label} file {path_str!r}: {exc}") from exc


def _render_refs_table(console, refs: list[dict[str, Any]], *, title: str = "Locked film references") -> None:
    from rich.table import Table

    if not refs:
        console.print("No locked film references registered yet.")
        return
    table = Table(title=title)
    for col in ("reference_id", "ver", "category", "name", "sha256", "rights_basis", "record_id"):
        table.add_column(col)
    for r in refs:
        rights = r.get("rights") or {}
        sha = str(r.get("content_sha256", ""))
        table.add_row(
            str(r.get("reference_id", "")),
            f"v{r.get('version', 1)}",
            str(r.get("category", "")),
            str(r.get("name", "")),
            sha[:12] + "…" if len(sha) > 12 else sha,
            str(rights.get("basis", "")),
            str(rights.get("record_id", "")),
        )
    console.print(table)


def _render_manifests_table(console, manifests: list[dict[str, Any]], *, title: str = "Film manifests") -> None:
    from rich.table import Table

    if not manifests:
        console.print(
            "No film manifests yet. Create one with `video-studio film-manifest create --file manifest.json`."
        )
        return
    table = Table(title=title)
    for col in ("film_id", "ver", "title", "format_version", "shots", "refs", "manifest_sha256"):
        table.add_column(col)
    for m in manifests:
        sha = str(m.get("manifest_sha256", ""))
        table.add_row(
            str(m.get("film_id", "")),
            f"v{m.get('version', 1)}",
            str(m.get("title", "")),
            str(m.get("format_version", "")),
            str(len(m.get("shot_plan") or [])),
            str(len(m.get("asset_references") or [])),
            sha[:12] + "…" if len(sha) > 12 else sha,
        )
    console.print(table)


def _render_manifest_detail(console, m: dict[str, Any]) -> None:
    from rich.table import Table

    console.print(
        f"FilmManifest [bold]{m.get('title')}[/] ([magenta]{m.get('film_id')}[/]) "
        f"v{m.get('version')} (latest=v{m.get('latest_version', m.get('version'))}, "
        f"format={m.get('format_version')}, timeline_rev={str(m.get('timeline_revision', ''))[:16]}, "
        f"brief_hash={str(m.get('brief_hash', ''))[:12]}, "
        f"manifest_sha256={str(m.get('manifest_sha256', ''))[:12]})"
    )
    shots = m.get("shot_plan") or []
    if shots:
        st = Table(title=f"Shot Plan ({len(shots)})")
        for col in ("shot_id", "mode", "dur_ms", "refs", "start_anchor", "end_anchor", "prompt"):
            st.add_column(col)
        for s in shots:
            ref_count = sum(
                len(s.get(k) or []) for k in ("character_refs", "location_refs", "prop_refs", "wardrobe_refs")
            )
            sa = s.get("start_anchor")
            ea = s.get("end_anchor")
            st.add_row(
                str(s.get("shot_id", "")),
                str(s.get("mode", "")),
                str(s.get("duration_ms", "")),
                str(ref_count),
                f"{str(sa['reference_id'])[:8]}@v{sa['version']}" if sa else "MISSING",
                f"{str(ea['reference_id'])[:8]}@v{ea['version']}" if ea else "MISSING",
                str(s.get("prompt", ""))[:60],
            )
        console.print(st)
    assets = m.get("asset_references") or []
    if assets:
        at = Table(title=f"Locked Asset References ({len(assets)})")
        for col in ("reference_id", "ver", "category", "name", "sha256", "rights"):
            at.add_column(col)
        for a in assets:
            rights = a.get("rights") or {}
            at.add_row(
                str(a.get("reference_id", "")),
                f"v{a.get('version', 1)}",
                str(a.get("category", "")),
                str(a.get("name", "")),
                str(a.get("sha256", ""))[:12] + "…",
                f"{rights.get('basis', '')}:{rights.get('record_id', '')}",
            )
        console.print(at)


def _build_ref_payload(args: argparse.Namespace, *, include_category: bool) -> dict[str, Any]:
    rights: dict[str, Any] = {
        "basis": args.rights_basis,
        "record_id": args.rights_record_id,
        "license": args.license or args.rights_basis,
        "source": args.source or "tenant-registered",
        "human_checked": bool(args.human_checked),
    }
    if args.author:
        rights["author"] = args.author
    if args.consent_sha256:
        rights["consent_attestation_sha256"] = args.consent_sha256

    body: dict[str, Any] = {"rights": rights}
    if include_category:
        body["category"] = args.category
    if args.name is not None:
        body["name"] = args.name
    if args.description is not None:
        body["description"] = args.description
    if args.media_type is not None:
        body["media_type"] = args.media_type
    if args.storage_uri is not None:
        body["storage_uri"] = args.storage_uri
    if args.size_bytes is not None:
        body["size_bytes"] = args.size_bytes

    if args.file is not None:
        path = Path(args.file).expanduser()
        if not path.is_file():
            raise ValueError(f"reference asset file not found: {path}")
        raw = path.read_bytes()
        if not raw:
            raise ValueError(f"reference asset file is empty: {path}")
        body["content_sha256"] = hashlib.sha256(raw).hexdigest()
        body["size_bytes"] = len(raw)
        if args.inline_bytes:
            body["content_b64"] = base64.b64encode(raw).decode("ascii")
        if args.storage_uri is None:
            body["storage_uri"] = path.name
    elif args.sha256 is not None:
        body["content_sha256"] = args.sha256.strip().lower()
    else:
        raise ValueError("pass either --file <path> or --sha256 <64-hex>")

    if args.metadata_file is not None:
        raw_meta = _load_json_file(args.metadata_file, label="metadata")
        if not isinstance(raw_meta, dict):
            raise ValueError("metadata JSON file must contain a JSON object")
        body["metadata"] = raw_meta

    return body


# ---------- Locked Reference Asset handlers ----------


def _refs_list(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        out = cli._client().list_film_references(
            category=args.category,
            reference_id=args.reference_id,
            latest_only=not args.all_versions,
            limit=args.limit,
        )
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(out, lambda: _render_refs_table(cli._console(), out.get("references") or []), args=args)
    return 0


def _refs_register(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        body = _build_ref_payload(args, include_category=True)
    except ValueError as exc:
        return _usage(str(exc), args)

    try:
        out = cli._client().register_film_reference(body)
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(
        out,
        lambda: _render_refs_table(cli._console(), [out], title="Registered reference asset"),
        args=args,
        quiet_value=str(out["reference_id"]),
    )
    return 0


def _refs_show(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        out = cli._client().get_film_reference(args.reference_id, version=args.version)
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(
        out,
        lambda: _render_refs_table(cli._console(), [out], title=f"Reference {out['reference_id']}"),
        args=args,
        quiet_value=str(out["reference_id"]),
    )
    return 0


def _refs_versions(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        out = cli._client().list_film_reference_versions(args.reference_id)
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(
        out,
        lambda: _render_refs_table(
            cli._console(),
            out.get("versions") or [],
            title=f"Reference {out['reference_id']} versions",
        ),
        args=args,
        quiet_value=str(out["reference_id"]),
    )
    return 0


def _refs_add_version(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        body = _build_ref_payload(args, include_category=False)
    except ValueError as exc:
        return _usage(str(exc), args)

    try:
        out = cli._client().add_film_reference_version(args.reference_id, body)
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(
        out,
        lambda: _render_refs_table(cli._console(), [out], title=f"Added version v{out['version']}"),
        args=args,
        quiet_value=f"{out['reference_id']}@v{out['version']}",
    )
    return 0


# ---------- FilmManifest handlers ----------


def _assemble_manifest_body(args: argparse.Namespace, *, is_create: bool) -> dict[str, Any]:
    body: dict[str, Any] = {}
    if args.file is not None:
        raw = _load_json_file(args.file, label="manifest")
        if not isinstance(raw, dict):
            raise ValueError("manifest JSON file must contain a JSON object")
        body.update(raw)
    if args.title is not None:
        body["title"] = args.title
    if args.format_version is not None:
        body["format_version"] = args.format_version
    if args.brief_hash is not None:
        body["brief_hash"] = args.brief_hash
    if args.brief_file is not None:
        raw_brief = _load_json_file(args.brief_file, label="brief")
        if not isinstance(raw_brief, dict):
            raise ValueError("brief JSON file must contain a JSON object")
        body["brief"] = raw_brief
    if args.timeline_revision is not None:
        body["timeline_revision"] = args.timeline_revision
    if args.timeline_file is not None:
        raw_tl = _load_json_file(args.timeline_file, label="timeline")
        if not isinstance(raw_tl, dict):
            raise ValueError("timeline JSON file must contain a JSON object")
        body["timeline"] = raw_tl
    if args.shots_file is not None:
        raw_shots = _load_json_file(args.shots_file, label="shots")
        if not isinstance(raw_shots, list):
            raise ValueError("shots JSON file must contain a JSON array")
        body["shot_plan"] = raw_shots
    if args.timeline_job_id is not None:
        body["timeline_job_id"] = args.timeline_job_id
    if is_create and args.film_record_id is not None:
        body["film_record_id"] = args.film_record_id
    if args.change_note is not None:
        body["change_note"] = args.change_note

    if is_create:
        if "title" not in body:
            raise ValueError("manifest creation requires --title or 'title' inside --file")
        if "shot_plan" not in body:
            raise ValueError("manifest creation requires --shots-file or 'shot_plan' inside --file")
    elif not body:
        raise ValueError("pass --file or at least one update flag to write a new immutable manifest version")
    return body


def _list(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        out = cli._client().list_film_manifests(limit=args.limit)
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(out, lambda: _render_manifests_table(cli._console(), out.get("manifests") or []), args=args)
    return 0


def _show(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        out = cli._client().get_film_manifest(args.film_id, version=args.version)
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(
        out,
        lambda: _render_manifest_detail(cli._console(), out),
        args=args,
        quiet_value=f"{out['film_id']}@v{out['version']}",
    )
    return 0


def _versions(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        out = cli._client().list_film_manifest_versions(args.film_id)
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(
        out,
        lambda: _render_manifests_table(
            cli._console(),
            out.get("versions") or [],
            title=f"Film manifest {out['film_id']} versions",
        ),
        args=args,
        quiet_value=str(out["film_id"]),
    )
    return 0


def _create(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        body = _assemble_manifest_body(args, is_create=True)
    except ValueError as exc:
        return _usage(str(exc), args)

    try:
        out = cli._client().create_film_manifest(body)
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(
        out,
        lambda: _render_manifest_detail(cli._console(), out),
        args=args,
        quiet_value=f"{out['film_id']}@v{out['version']}",
    )
    return 0


def _update(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        body = _assemble_manifest_body(args, is_create=False)
    except ValueError as exc:
        return _usage(str(exc), args)

    try:
        out = cli._client().create_film_manifest_version(args.film_id, body)
    except ClientError as exc:
        return _failed(exc, args)

    cli_output.emit(
        out,
        lambda: _render_manifest_detail(cli._console(), out),
        args=args,
        quiet_value=f"{out['film_id']}@v{out['version']}",
    )
    return 0


def _validate(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        out = cli._client().validate_film_manifest(args.film_id, version=args.version)
    except ClientError as exc:
        return _failed(exc, args)

    def _render_human() -> None:
        console = cli._console()
        status_txt = "[green]OK[/]" if out.get("ok") else "[red]INVALID[/]"
        console.print(
            f"FilmManifest [magenta]{out['film_id']}[/] v{out['version']} validation: {status_txt} "
            f"(sha256={str(out.get('manifest_sha256', ''))[:12]})"
        )
        for err in out.get("errors") or []:
            console.print(f"  ✗ {err}")
        shots = out.get("shot_readiness") or []
        if shots:
            t = Table(title="Shot generation readiness")
            for col in ("shot_id", "mode", "start_anchor", "end_anchor", "ready"):
                t.add_column(col)
            for s in shots:
                t.add_row(
                    str(s["shot_id"]),
                    str(s["mode"]),
                    "yes" if s["has_start_anchor"] else "no",
                    "yes" if s["has_end_anchor"] else "no",
                    "yes" if s["generation_ready"] else "no",
                )
            console.print(t)

    cli_output.emit(out, _render_human, args=args, quiet_value="ok" if out.get("ok") else "invalid")
    return 0 if out.get("ok") else cli_output.EXIT_VALIDATION


def _check_generation(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    body: dict[str, Any] = {
        "shot_id": args.shot,
        "tier": args.tier,
        "provider": args.provider,
        "model": args.model,
        "width": args.width,
        "height": args.height,
    }
    if args.version is not None:
        body["version"] = args.version
    if args.config_file is not None:
        try:
            cfg = _load_json_file(args.config_file, label="config")
        except ValueError as exc:
            return _usage(str(exc), args)
        if not isinstance(cfg, dict):
            return _usage("config JSON file must contain a JSON object", args)
        body["config"] = cfg

    try:
        out = cli._client().validate_film_generation_request(args.film_id, body)
    except ClientError as exc:
        return _failed(exc, args)

    def _render_human() -> None:
        console = cli._console()
        console.print(
            f"Generation contract OK for [magenta]{out['manifest_id']}[/] v{out['manifest_version']} "
            f"shot [cyan]{out['shot_id']}[/] (mode={out['mode']}, tier={out['tier']}, "
            f"{out['width']}x{out['height']}, refs={len(out.get('references') or [])}, "
            f"input_sha256={str(out['input_sha256'])[:12]})"
        )

    cli_output.emit(out, _render_human, args=args, quiet_value=str(out["input_sha256"]))
    return 0


def _add_ref_common_args(p: argparse.ArgumentParser, *, name_required: bool) -> None:
    p.add_argument("--name", required=name_required, default=None, help="human-readable reference name")
    p.add_argument("--file", default=None, help="local asset file to hash with SHA-256")
    p.add_argument("--sha256", default=None, help="precomputed 64-hex SHA-256 content hash")
    p.add_argument(
        "--inline-bytes",
        dest="inline_bytes",
        action="store_true",
        help="send file bytes as base64 for server-side hash verification",
    )
    p.add_argument(
        "--rights-basis", dest="rights_basis", required=True, choices=RIGHTS_BASES, help="asset rights basis"
    )
    p.add_argument("--rights-record-id", dest="rights_record_id", required=True, help="rights/license record id")
    p.add_argument("--license", default=None, help="license label (defaults to rights-basis)")
    p.add_argument("--source", default=None, help="asset provenance source")
    p.add_argument("--author", default=None, help="asset author or creator attribution")
    p.add_argument("--human-checked", dest="human_checked", action="store_true", help="mark rights human-checked")
    p.add_argument("--consent-sha256", dest="consent_sha256", default=None, help="optional 64-hex consent attestation")
    p.add_argument("--description", default=None, help="optional asset description")
    p.add_argument("--media-type", dest="media_type", default=None, help="MIME type (e.g. image/png)")
    p.add_argument(
        "--size-bytes", dest="size_bytes", type=int, default=None, help="asset byte length when using --sha256"
    )
    p.add_argument("--storage-uri", dest="storage_uri", default=None, help="optional asset storage URI")
    p.add_argument("--metadata-file", dest="metadata_file", default=None, help="optional JSON metadata file")


def _add_manifest_write_args(p: argparse.ArgumentParser, *, is_create: bool) -> None:
    p.add_argument("--file", default=None, help="path to JSON manifest payload")
    p.add_argument("--title", default=None, help="film title")
    p.add_argument("--format-version", dest="format_version", default=None, help="format spec version")
    p.add_argument("--brief-file", dest="brief_file", default=None, help="path to structured brief JSON file")
    p.add_argument("--brief-hash", dest="brief_hash", default=None, help="64-hex SHA-256 brief hash")
    p.add_argument("--timeline-revision", dest="timeline_revision", default=None, help="canonical timeline revision")
    p.add_argument("--timeline-file", dest="timeline_file", default=None, help="canonical Timeline JSON file")
    p.add_argument("--shots-file", dest="shots_file", default=None, help="JSON array of shot_plan items")
    p.add_argument("--timeline-job-id", dest="timeline_job_id", default=None, help="optional linked job UUID")
    if is_create:
        p.add_argument("--film-record-id", dest="film_record_id", default=None, help="optional linked film UUID")
    p.add_argument("--change-note", dest="change_note", default=None, help="reason for writing this version")


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "film-manifest",
        help="Versioned FilmManifest (Film State) with locked references and shot anchor frames",
    )
    psub = p.add_subparsers(dest="fm_cmd", required=True)

    ls = psub.add_parser("list", help="List this tenant's versioned film manifests")
    ls.add_argument("--limit", type=int, default=100, help="maximum film manifests to return (1-500)")
    ls.set_defaults(func=_list)

    sh = psub.add_parser("show", help="Read immutable Film State for a film manifest (latest or --version)")
    sh.add_argument("film_id", help="film manifest UUID")
    sh.add_argument("--version", type=int, default=None, help="specific immutable version number (>= 1)")
    sh.set_defaults(func=_show)

    vs = psub.add_parser("versions", help="List all immutable versions of a film manifest")
    vs.add_argument("film_id", help="film manifest UUID")
    vs.set_defaults(func=_versions)

    cr = psub.add_parser("create", help="Create version 1 of an immutable FilmManifest")
    _add_manifest_write_args(cr, is_create=True)
    cr.set_defaults(func=_create)

    up = psub.add_parser("update", help="Write a new immutable FilmManifest version without mutating earlier ones")
    up.add_argument("film_id", help="film manifest UUID")
    _add_manifest_write_args(up, is_create=False)
    up.set_defaults(func=_update)

    vl = psub.add_parser("validate", help="Re-validate manifest citations, anchor frames, and content hashes")
    vl.add_argument("film_id", help="film manifest UUID")
    vl.add_argument("--version", type=int, default=None, help="specific immutable version number (>= 1)")
    vl.set_defaults(func=_validate)

    cg = psub.add_parser(
        "check-generation",
        help="Validate and build a shot generation request contract (rejects generative shots without both anchors)",
    )
    cg.add_argument("film_id", help="film manifest UUID")
    cg.add_argument("--shot", required=True, help="shot_id from shot_plan")
    cg.add_argument("--version", type=int, default=None, help="specific immutable version number (>= 1)")
    cg.add_argument("--tier", choices=TIERS, default="draft", help="generation tier (draft or final)")
    cg.add_argument("--provider", default="unassigned", help="provider adapter name")
    cg.add_argument("--model", default="unassigned", help="model identifier")
    cg.add_argument("--width", type=int, default=1920, help="even pixel width (default 1920)")
    cg.add_argument("--height", type=int, default=1080, help="even pixel height (default 1080)")
    cg.add_argument("--config-file", dest="config_file", default=None, help="optional provider config JSON file")
    cg.set_defaults(func=_check_generation)

    refs = psub.add_parser(
        "refs",
        help="Manage locked character sheet, location, prop, wardrobe, and anchor frame reference assets",
    )
    rsub = refs.add_subparsers(dest="fm_refs_cmd", required=True)

    r_list = rsub.add_parser("list", help="List registered locked reference assets")
    r_list.add_argument("--category", choices=CATEGORIES, default=None, help="filter by reference category")
    r_list.add_argument("--reference-id", dest="reference_id", default=None, help="filter by reference UUID")
    r_list.add_argument(
        "--all-versions",
        dest="all_versions",
        action="store_true",
        help="return every immutable version instead of latest only",
    )
    r_list.add_argument("--limit", type=int, default=100, help="maximum references to return (1-500)")
    r_list.set_defaults(func=_refs_list)

    r_reg = rsub.add_parser("register", help="Register version 1 of a locked reference asset with rights and SHA-256")
    r_reg.add_argument("--category", required=True, choices=CATEGORIES, help="reference asset category")
    _add_ref_common_args(r_reg, name_required=True)
    r_reg.set_defaults(func=_refs_register)

    r_show = rsub.add_parser("show", help="Show one locked reference asset (latest or --version)")
    r_show.add_argument("reference_id", help="locked reference UUID")
    r_show.add_argument("--version", type=int, default=None, help="specific immutable version number (>= 1)")
    r_show.set_defaults(func=_refs_show)

    r_vers = rsub.add_parser("versions", help="List all immutable versions of a locked reference asset")
    r_vers.add_argument("reference_id", help="locked reference UUID")
    r_vers.set_defaults(func=_refs_versions)

    r_add = rsub.add_parser("add-version", help="Append a new immutable version to an existing locked reference asset")
    r_add.add_argument("reference_id", help="locked reference UUID")
    _add_ref_common_args(r_add, name_required=False)
    r_add.set_defaults(func=_refs_add_version)
