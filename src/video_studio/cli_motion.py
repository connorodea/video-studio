"""`video-studio motion engines | templates | validate | render` — pluggable motion engines.

Generic CLI shared across all motion-engine lanes (see motion-shared/README.md). Supports local engine execution
(default) and remote API calls via ``--remote`` (``/v1/motion/*``). Every subcommand supports ``--json`` for
single-document machine-readable output and never prompts.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def _emit_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False))


def _failed(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 1


def _load_spec_file(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"cannot read spec file {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"spec in {path} must be a JSON object")
    return data


def _ffprobe_summary(path: Path) -> dict[str, Any]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe or not path.is_file():
        return {}
    proc = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    data = json.loads(proc.stdout)
    streams = data.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}
    fps = 0.0
    if vstream:
        rate = vstream.get("avg_frame_rate") or vstream.get("r_frame_rate") or "0/1"
        if "/" in rate:
            num, _, den = rate.partition("/")
            if float(den) > 0:
                fps = float(num) / float(den)
        else:
            fps = float(rate)
    duration_s = float(fmt.get("duration") or (vstream.get("duration") if vstream else 0.0) or 0.0)
    return {
        "width": int(vstream["width"]) if vstream and vstream.get("width") else 0,
        "height": int(vstream["height"]) if vstream and vstream.get("height") else 0,
        "duration_s": round(duration_s, 3),
        "fps": round(fps, 3),
        "codec": vstream.get("codec_name") if vstream else None,
        "has_audio": astream is not None,
        "size_bytes": path.stat().st_size,
    }


def _engines(args: argparse.Namespace) -> int:
    if args.remote:
        from video_studio import cli
        from video_studio.client import ClientError

        try:
            rows = cli._client().motion_engines()
        except ClientError as exc:
            return _failed(str(exc))
    else:
        from video_studio.motion.registry import ENGINES, get_engine

        rows = []
        for name in sorted(ENGINES):
            try:
                engine = get_engine(name)
                ok, reason = engine.available()
                rows.append(
                    {
                        "name": engine.name,
                        "summary": engine.summary,
                        "license": engine.license,
                        "available": bool(ok),
                        "reason": reason,
                    }
                )
            except Exception as exc:
                rows.append(
                    {
                        "name": name,
                        "summary": "",
                        "license": "",
                        "available": False,
                        "reason": f"failed to load engine: {exc}",
                    }
                )

    if args.json:
        _emit_json(rows)
        return 0

    from rich.table import Table

    from video_studio import cli

    table = Table("name", "available", "license", "summary", "reason")
    for row in rows:
        avail = "[green]yes[/]" if row.get("available") else "[red]no[/]"
        table.add_row(
            str(row.get("name", "")),
            avail,
            str(row.get("license", "")),
            str(row.get("summary", "")),
            str(row.get("reason", "")),
        )
    cli._console().print(table)
    return 0


def _templates(args: argparse.Namespace) -> int:
    if args.remote:
        from video_studio import cli
        from video_studio.client import ClientError

        try:
            items = cli._client().motion_templates(args.engine)
        except ClientError as exc:
            return _failed(str(exc))
    else:
        from video_studio.motion.registry import get_engine

        try:
            engine = get_engine(args.engine)
        except KeyError as exc:
            return _failed(str(exc))
        items = engine.templates()

    if args.json:
        _emit_json(items)
        return 0

    from rich.table import Table

    from video_studio import cli

    table = Table("id", "summary")
    for item in items:
        table.add_row(str(item.get("id", "")), str(item.get("summary", "")))
    cli._console().print(table)
    return 0


def _validate(args: argparse.Namespace) -> int:
    try:
        spec = _load_spec_file(args.spec)
    except ValueError as exc:
        return _failed(str(exc))

    if args.remote:
        from video_studio import cli
        from video_studio.client import ClientError

        try:
            result = cli._client().motion_validate(args.engine, spec)
        except ClientError as exc:
            return _failed(str(exc))
        ok = bool(result.get("ok", True))
        if args.json:
            _emit_json(result)
        elif ok:
            print(f"valid: {args.engine} ({args.spec})")
        else:
            for err in result.get("errors") or []:
                print(f"{err.get('path', '/')}: {err.get('message', '')}", file=sys.stderr)
        return 0 if ok else 1

    from video_studio.motion.base import MotionSpecError
    from video_studio.motion.registry import get_engine

    try:
        engine = get_engine(args.engine)
    except KeyError as exc:
        return _failed(str(exc))

    try:
        engine.validate(spec)
    except MotionSpecError as exc:
        payload = {"ok": False, "engine": args.engine, "errors": exc.errors}
        if args.json:
            _emit_json(payload)
        else:
            for err in exc.errors:
                print(f"invalid {err['path']}: {err['message']}", file=sys.stderr)
        return 1

    payload = {"ok": True, "engine": args.engine, "errors": []}
    if args.json:
        _emit_json(payload)
    else:
        print(f"valid: {args.engine} ({args.spec})")
    return 0


def _render(args: argparse.Namespace) -> int:
    try:
        spec = _load_spec_file(args.spec)
    except ValueError as exc:
        return _failed(str(exc))

    if args.remote:
        from video_studio import cli
        from video_studio.client import ClientError

        try:
            job = cli._client().motion_render(args.engine, spec, idempotency_key=args.idempotency_key)
        except ClientError as exc:
            return _failed(str(exc))
        if args.json:
            _emit_json(job)
        else:
            job_id = job.get("id") or job.get("job_id") or ""
            print(f"queued remote motion render ({args.engine}): {job_id}")
        return 0

    if args.output is None:
        return _failed("-o / --output is required for local motion render")

    from video_studio.motion.base import MotionSpecError
    from video_studio.motion.registry import get_engine

    try:
        engine = get_engine(args.engine)
    except KeyError as exc:
        return _failed(str(exc))

    try:
        result = engine.render(spec, args.output)
    except MotionSpecError as exc:
        if args.json:
            _emit_json({"ok": False, "engine": args.engine, "errors": exc.errors})
        else:
            for err in exc.errors:
                print(f"invalid {err['path']}: {err['message']}", file=sys.stderr)
        return 1
    except Exception as exc:
        return _failed(str(exc))

    probe = result.meta.get("ffprobe") if isinstance(result.meta, dict) else None
    if not probe:
        probe = _ffprobe_summary(result.path)

    payload = {
        "engine": args.engine,
        "path": str(result.path),
        "duration_s": result.duration_s,
        "width": result.width,
        "height": result.height,
        "fps": result.fps,
        "ffprobe": probe,
        "meta": result.meta,
    }
    if args.json:
        _emit_json(payload)
    else:
        print(f"rendered {result.path} ({result.width}x{result.height}, {result.duration_s:.2f}s @ {result.fps:g} fps)")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    from video_studio.cli import subcommands

    g = subcommands(sub, "motion", help="Pluggable motion engines: engines, templates, validate, render")

    p = g.add_parser("engines", help="List available motion engines and dependency status")
    p.add_argument("--json", action="store_true", help="Output one JSON document on stdout")
    p.add_argument("--remote", action="store_true", help="Query the connected Studio server (/v1/motion/engines)")
    p.set_defaults(func=_engines)

    p = g.add_parser("templates", help="List templates and JSON Schemas for a motion engine")
    p.add_argument("engine", help="Motion engine name (e.g. manim)")
    p.add_argument("--json", action="store_true", help="Output one JSON document on stdout")
    p.add_argument("--remote", action="store_true", help="Query the connected Studio server")
    p.set_defaults(func=_templates)

    p = g.add_parser("validate", help="Validate a motion spec JSON file against an engine")
    p.add_argument("engine", help="Motion engine name (e.g. manim)")
    p.add_argument("spec", type=Path, help="Path to motion spec JSON file")
    p.add_argument("--json", action="store_true", help="Output one JSON document on stdout")
    p.add_argument("--remote", action="store_true", help="Validate via the connected Studio server")
    p.set_defaults(func=_validate)

    p = g.add_parser("render", help="Render a motion spec JSON file to an MP4 video")
    p.add_argument("engine", help="Motion engine name (e.g. manim)")
    p.add_argument("spec", type=Path, help="Path to motion spec JSON file")
    p.add_argument("-o", "--output", type=Path, help="Destination MP4 file path (required for local render)")
    p.add_argument("--json", action="store_true", help="Output one JSON document on stdout")
    p.add_argument("--remote", action="store_true", help="Queue an async render job on the Studio server")
    p.add_argument("--idempotency-key", dest="idempotency_key", help="Optional Idempotency-Key for --remote")
    p.set_defaults(func=_render)
