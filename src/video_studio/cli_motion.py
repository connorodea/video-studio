"""`video-studio motion`: list, inspect, validate, and render declarative motion-engine specs.

video-studio motion engines [--json]
video-studio motion templates <engine> [--json]
video-studio motion validate <engine> <spec.json> [--json]
video-studio motion render <engine> <spec.json> -o <out.mp4> [--json]
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from video_studio.cli import subcommands


def _read_spec(spec_arg: str) -> dict[str, Any]:
    if spec_arg == "-":
        raw = sys.stdin.read()
    else:
        path = Path(spec_arg).expanduser()
        raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("spec must be a JSON object")
    return data


def _ffprobe_summary(path: Path) -> dict[str, Any]:
    """Return a concise ffprobe summary for a rendered video file, or {} if ffprobe is unavailable."""
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None or not path.is_file():
        return {}
    proc = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=format_name,duration,size:stream=codec_type,codec_name,width,height,pix_fmt,avg_frame_rate,nb_frames",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {}
    fmt = payload.get("format") or {}
    streams = payload.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), streams[0] if streams else {})
    summary: dict[str, Any] = {}
    if fmt.get("format_name"):
        summary["format"] = fmt["format_name"]
    if fmt.get("duration") is not None:
        try:
            summary["duration_s"] = round(float(fmt["duration"]), 4)
        except (TypeError, ValueError):
            pass
    if fmt.get("size") is not None:
        try:
            summary["size_bytes"] = int(fmt["size"])
        except (TypeError, ValueError):
            pass
    for key in ("codec_name", "width", "height", "pix_fmt", "avg_frame_rate", "nb_frames"):
        if video.get(key) is not None:
            summary[key] = video[key]
    return summary


def _engines(args: argparse.Namespace) -> int:
    from video_studio.motion import ENGINES, get_engine

    rows: list[dict[str, Any]] = []
    for name in sorted(ENGINES):
        try:
            eng = get_engine(name)
            ok, reason = eng.available()
            rows.append(
                {
                    "name": eng.name,
                    "summary": eng.summary,
                    "license": eng.license,
                    "available": bool(ok),
                    "reason": reason,
                }
            )
        except Exception as exc:  # noqa: BLE001
            rows.append(
                {
                    "name": name,
                    "summary": "",
                    "license": "",
                    "available": False,
                    "reason": str(exc),
                }
            )
    if args.json:
        print(json.dumps(rows, ensure_ascii=False))
        return 0
    from rich.table import Table

    from video_studio import cli

    table = Table(title=f"Motion engines ({len(rows)})")
    for col in ("engine", "license", "status", "summary"):
        table.add_column(col)
    for row in rows:
        status = "[green]available[/]" if row["available"] else f"[yellow]unavailable[/]: {row['reason']}"
        table.add_row(row["name"], row["license"], status, row["summary"])
    cli._console().print(table)
    return 0


def _templates(args: argparse.Namespace) -> int:
    from video_studio.motion import get_engine

    try:
        engine = get_engine(args.engine)
    except KeyError as exc:
        print(f"motion templates: {exc}", file=sys.stderr)
        return 1
    items = engine.templates()
    if args.json:
        print(json.dumps(items, ensure_ascii=False))
        return 0
    from rich.table import Table

    from video_studio import cli

    table = Table(title=f"Motion templates ({engine.name})")
    for col in ("id", "summary", "params"):
        table.add_column(col)
    for item in items:
        props = ", ".join((item.get("params") or {}).get("properties", {}).keys())
        table.add_row(item["id"], item["summary"], props)
    cli._console().print(table)
    return 0


def _validate(args: argparse.Namespace) -> int:
    from video_studio.motion import get_engine
    from video_studio.motion.base import MotionSpecError

    try:
        engine = get_engine(args.engine)
        spec = _read_spec(args.spec)
    except (KeyError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"motion validate: {exc}", file=sys.stderr)
        return 1

    try:
        engine.validate(spec)
    except MotionSpecError as exc:
        if args.json:
            print(json.dumps({"valid": False, "engine": engine.name, "errors": exc.errors}, ensure_ascii=False))
        else:
            for err in exc.errors:
                print(f"{err['path']}: {err['message']}", file=sys.stderr)
        return 1

    if args.json:
        print(
            json.dumps(
                {"valid": True, "engine": engine.name, "template": spec.get("template"), "errors": []},
                ensure_ascii=False,
            )
        )
    else:
        print(f"valid: {engine.name} ({spec.get('template')})")
    return 0


def _render(args: argparse.Namespace) -> int:
    from video_studio.motion import get_engine
    from video_studio.motion.base import MotionSpecError

    try:
        engine = get_engine(args.engine)
        spec = _read_spec(args.spec)
        engine.validate(spec)
    except MotionSpecError as exc:
        for err in exc.errors:
            print(f"{err['path']}: {err['message']}", file=sys.stderr)
        return 1
    except (KeyError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"motion render: {exc}", file=sys.stderr)
        return 1

    ok, reason = engine.available()
    if not ok:
        print(f"motion render: engine {engine.name!r} unavailable: {reason}", file=sys.stderr)
        return 1

    out = Path(args.out).expanduser()
    try:
        result = engine.render(spec, out)
    except Exception as exc:  # noqa: BLE001
        print(f"motion render: {exc}", file=sys.stderr)
        return 1

    probe = _ffprobe_summary(result.path)
    payload: dict[str, Any] = {
        "engine": engine.name,
        "path": str(result.path),
        "duration_s": result.duration_s,
        "width": result.width,
        "height": result.height,
        "fps": result.fps,
        "meta": result.meta,
        "ffprobe": probe,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        codec = probe.get("codec_name", "")
        suffix = f", {codec}" if codec else ""
        dims = f"{result.width}x{result.height}"
        print(f"Saved {result.path} ({dims}, {result.duration_s:g}s @ {result.fps:g}fps{suffix})")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    motion = subcommands(sub, "motion", help="List, validate, and render declarative motion-engine animations")

    engines = motion.add_parser("engines", help="List registered motion engines and availability")
    engines.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    engines.set_defaults(func=_engines)

    templates = motion.add_parser("templates", help="List built-in templates and parameter schemas for an engine")
    templates.add_argument("engine", help="Motion engine name (e.g. pixel)")
    templates.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    templates.set_defaults(func=_templates)

    validate = motion.add_parser("validate", help="Validate a motion spec JSON file against an engine")
    validate.add_argument("engine", help="Motion engine name (e.g. pixel)")
    validate.add_argument("spec", help="Path to spec JSON file (or '-' for stdin)")
    validate.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    validate.set_defaults(func=_validate)

    render = motion.add_parser("render", help="Render a motion spec JSON file to video")
    render.add_argument("engine", help="Motion engine name (e.g. pixel)")
    render.add_argument("spec", help="Path to spec JSON file (or '-' for stdin)")
    render.add_argument("-o", "--out", required=True, help="Output video path (e.g. out.mp4)")
    render.add_argument("--json", action="store_true", help="Print machine-readable JSON with ffprobe summary")
    render.set_defaults(func=_render)
