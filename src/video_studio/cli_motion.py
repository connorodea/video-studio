"""Generic CLI group `video-studio motion`: discover engines/templates, validate specs, render, and analyze beats.

Every command calls the HTTP API via Client, supports `--json`, never prompts when non-TTY or `--yes`,
and returns non-zero on error.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any


def _emit_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False))


def _load_spec(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"spec file not found: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("spec JSON must be an object")
    return raw


def _engines(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli
    from video_studio.client import ClientError

    try:
        rows = cli._client().motion_engines()
    except ClientError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        _emit_json(rows)
        return 0

    table = Table(title="Motion engines")
    for col in ("name", "license", "available", "summary", "reason"):
        table.add_column(col)
    for row in rows:
        table.add_row(
            str(row.get("name", "")),
            str(row.get("license", "")),
            "yes" if row.get("available") else "no",
            str(row.get("summary", "")),
            str(row.get("reason", "")),
        )
    cli._console().print(table)
    return 0


def _templates(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli
    from video_studio.client import ClientError

    try:
        rows = cli._client().motion_templates(args.engine)
    except ClientError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        _emit_json(rows)
        return 0

    table = Table(title=f"Motion templates ({args.engine})")
    for col in ("id", "summary", "required"):
        table.add_column(col)
    for row in rows:
        req = ", ".join((row.get("params") or {}).get("required") or [])
        table.add_row(str(row.get("id", "")), str(row.get("summary", "")), req)
    cli._console().print(table)
    return 0


def _validate(args: argparse.Namespace) -> int:
    from video_studio import cli
    from video_studio.client import ClientError

    try:
        spec = _load_spec(args.spec)
        result = cli._client().motion_validate(args.engine, spec)
    except (ClientError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    valid = bool(result.get("valid"))
    if args.json:
        _emit_json(result)
        return 0 if valid else 1

    if valid:
        cli._console().print(f"valid ({result.get('engine', args.engine)})")
        return 0
    for err in result.get("errors") or []:
        print(f"{err.get('path', '/')}: {err.get('message', 'invalid')}", file=sys.stderr)
    return 1


def _probe_if_video(path: Path) -> dict[str, Any] | None:
    try:
        from video_studio.motion.engines.beats import probe_media

        return probe_media(path)
    except Exception:
        return None


def _render(args: argparse.Namespace) -> int:
    from video_studio import cli
    from video_studio.client import ClientError

    try:
        spec = _load_spec(args.spec)
        client = cli._client()
        idem_key = args.idempotency_key or f"motion-{uuid.uuid4().hex}"
        job = client.motion_render(args.engine, spec, idempotency_key=idem_key)
    except (ClientError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.no_wait:
        if args.json:
            _emit_json(job)
        else:
            cli._console().print(f"queued {job.get('id')} ({job.get('status')})")
        return 0

    try:
        job = client.wait_for_job(str(job["id"]), timeout_s=float(args.timeout))
    except ClientError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    status = job.get("status")
    if status != "succeeded":
        reason = job.get("error") or status or "render did not succeed"
        if args.json:
            _emit_json(job)
        print(f"error: motion render failed ({reason})", file=sys.stderr)
        return 1

    payload: dict[str, Any] = {"job": job}
    if args.output is not None:
        out_path = Path(args.output)
        try:
            files = client.files(str(job["id"]))
            url = files.get("output.mp4")
            if not url:
                raise ValueError("job succeeded without an output.mp4 download link")
            saved = client.download(url, out_path)
        except (ClientError, OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        payload["path"] = str(saved)
        probed = _probe_if_video(saved)
        if probed is not None:
            payload["ffprobe"] = probed
        elif isinstance(job.get("result"), dict):
            res = job["result"]
            payload["ffprobe"] = {
                "path": str(saved),
                "width": res.get("width"),
                "height": res.get("height"),
                "fps": res.get("fps"),
                "duration_s": round(float(res["duration_ms"]) / 1000.0, 4) if res.get("duration_ms") else None,
            }

    if args.json:
        _emit_json(payload)
    else:
        res = job.get("result") or {}
        dest_note = f" -> {payload['path']}" if "path" in payload else ""
        cli._console().print(
            f"rendered {job.get('id')} ({res.get('width', '?')}x{res.get('height', '?')}, "
            f"{res.get('duration_ms', '?')} ms){dest_note}"
        )
    return 0


def _beats_analyze(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli
    from video_studio.client import ClientError

    audio_path = Path(args.audio).expanduser()
    if not audio_path.is_file():
        print(f"error: audio file not found: {audio_path}", file=sys.stderr)
        return 1

    try:
        analysis = cli._client().motion_beats_analyze(audio_path)
    except (ClientError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        _emit_json(analysis)
        return 0

    console = cli._console()
    console.print(
        f"tempo: {analysis.get('tempo_bpm', 0)} BPM | "
        f"beats: {analysis.get('beat_count', 0)} | "
        f"duration: {analysis.get('duration_s', 0)} s"
    )
    sections = analysis.get("sections") or []
    if sections:
        table = Table(title="Sections")
        for col in ("index", "start_s", "end_s", "duration_s", "mean_energy"):
            table.add_column(col)
        for sec in sections:
            table.add_row(
                str(sec.get("index", "")),
                str(sec.get("start_s", "")),
                str(sec.get("end_s", "")),
                str(sec.get("duration_s", "")),
                str(sec.get("mean_energy", "")),
            )
        console.print(table)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    from video_studio.cli import subcommands

    g = subcommands(sub, "motion", help="Motion engines: engines, templates, validate, render, beats-analyze")

    p = g.add_parser("engines", help="List available motion engines")
    p.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    p.set_defaults(func=_engines)

    p = g.add_parser("templates", help="List templates supported by a motion engine")
    p.add_argument("engine", help="Motion engine name (e.g. beats)")
    p.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    p.set_defaults(func=_templates)

    p = g.add_parser("validate", help="Validate a motion spec JSON file against an engine")
    p.add_argument("engine", help="Motion engine name (e.g. beats)")
    p.add_argument("spec", type=Path, help="Path to JSON spec file")
    p.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    p.set_defaults(func=_validate)

    p = g.add_parser("render", help="Queue and render a video with a motion engine")
    p.add_argument("engine", help="Motion engine name (e.g. beats)")
    p.add_argument("spec", type=Path, help="Path to JSON spec file")
    p.add_argument("-o", "--output", type=Path, help="Download finished MP4 to this path")
    p.add_argument("--idempotency-key", help="Optional Idempotency-Key for safe retries")
    p.add_argument("--no-wait", action="store_true", help="Return immediately after queueing the job")
    p.add_argument("--timeout", type=float, default=300.0, help="Max seconds to wait for render completion")
    p.add_argument("--yes", action="store_true", help="Run non-interactively without prompting")
    p.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    p.set_defaults(func=_render)

    p = g.add_parser("beats-analyze", help="Analyze an audio file for tempo, beats, onset strength, and sections")
    p.add_argument("audio", type=Path, help="Path to local audio file (mp3, wav, m4a, flac, ogg)")
    p.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    p.set_defaults(func=_beats_analyze)
