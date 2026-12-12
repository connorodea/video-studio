"""`video-studio motion`: inspect, validate, and render pluggable motion-engine specs.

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


def _emit_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False))


def _load_spec(path_str: str) -> dict[str, Any]:
    if path_str == "-":
        raw = sys.stdin.read()
    else:
        raw = Path(path_str).read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("spec JSON must be an object")
    return data


def _ffprobe_summary(path: Path) -> dict[str, Any] | None:
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None or not path.is_file():
        return None
    proc = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration,size,format_name:stream=codec_name,codec_type,width,height,r_frame_rate,nb_frames",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    fmt = payload.get("format") or {}
    streams = payload.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    summary: dict[str, Any] = {
        "format": fmt.get("format_name"),
        "size_bytes": int(fmt["size"]) if str(fmt.get("size", "")).isdigit() else path.stat().st_size,
    }
    if fmt.get("duration") is not None:
        try:
            summary["duration_s"] = round(float(fmt["duration"]), 4)
        except ValueError:
            pass
    if vstream:
        summary["codec"] = vstream.get("codec_name")
        if vstream.get("width") is not None:
            summary["width"] = int(vstream["width"])
        if vstream.get("height") is not None:
            summary["height"] = int(vstream["height"])
        if vstream.get("r_frame_rate"):
            summary["r_frame_rate"] = vstream["r_frame_rate"]
        if str(vstream.get("nb_frames", "")).isdigit():
            summary["frames"] = int(vstream["nb_frames"])
    return summary


def _engines(args: argparse.Namespace) -> int:
    from video_studio.motion.registry import ENGINES, get_engine

    rows: list[dict[str, Any]] = []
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
                    "reason": str(exc),
                }
            )
    if args.json:
        _emit_json(rows)
        return 0
    from rich.table import Table

    from video_studio import cli

    table = Table(title="Motion engines")
    for col in ("name", "license", "available", "summary", "reason"):
        table.add_column(col)
    for row in rows:
        table.add_row(
            row["name"],
            row["license"],
            "yes" if row["available"] else "no",
            row["summary"],
            row["reason"],
        )
    cli._console().print(table)
    return 0


def _templates(args: argparse.Namespace) -> int:
    from video_studio.motion.registry import get_engine

    try:
        engine = get_engine(args.engine)
    except KeyError as exc:
        print(f"motion templates: {exc}", file=sys.stderr)
        return 1
    rows = engine.templates()
    if args.json:
        _emit_json(rows)
        return 0
    from rich.table import Table

    from video_studio import cli

    table = Table(title=f"Templates for {engine.name}")
    for col in ("id", "summary"):
        table.add_column(col)
    for row in rows:
        table.add_row(str(row["id"]), str(row["summary"]))
    cli._console().print(table)
    return 0


def _validate(args: argparse.Namespace) -> int:
    from video_studio.motion.base import MotionSpecError
    from video_studio.motion.registry import get_engine

    try:
        engine = get_engine(args.engine)
    except KeyError as exc:
        print(f"motion validate: {exc}", file=sys.stderr)
        return 1
    try:
        spec = _load_spec(args.spec)
    except (OSError, ValueError) as exc:
        print(f"motion validate: {exc}", file=sys.stderr)
        return 1
    try:
        engine.validate(spec)
    except MotionSpecError as exc:
        if args.json:
            _emit_json({"ok": False, "engine": engine.name, "errors": exc.errors})
        else:
            for err in exc.errors:
                print(f"motion validate: {err['path']}: {err['message']}", file=sys.stderr)
        return 1
    if args.json:
        _emit_json({"ok": True, "engine": engine.name, "template": spec.get("template")})
    else:
        print(f"ok: valid {engine.name} spec")
    return 0


def _render(args: argparse.Namespace) -> int:
    from video_studio.motion.base import MotionSpecError
    from video_studio.motion.registry import get_engine

    try:
        engine = get_engine(args.engine)
    except KeyError as exc:
        print(f"motion render: {exc}", file=sys.stderr)
        return 1
    try:
        spec = _load_spec(args.spec)
    except (OSError, ValueError) as exc:
        print(f"motion render: {exc}", file=sys.stderr)
        return 1
    try:
        result = engine.render(spec, Path(args.output))
    except MotionSpecError as exc:
        if args.json:
            _emit_json({"ok": False, "engine": engine.name, "errors": exc.errors})
        else:
            for err in exc.errors:
                print(f"motion render: {err['path']}: {err['message']}", file=sys.stderr)
        return 1
    except Exception as exc:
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
        _emit_json(payload)
    else:
        extra = ""
        if probe and probe.get("codec"):
            extra = f", {probe['codec']}, {probe.get('size_bytes', 0)} bytes"
        print(
            f"Saved {result.path} ({result.width}x{result.height} @ {result.fps:g} fps, {result.duration_s:g}s{extra})."
        )
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    motion = subcommands(sub, "motion", help="Inspect, validate, and render declarative motion-engine specs")

    p_engines = motion.add_parser("engines", help="List available motion engines")
    p_engines.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_engines.set_defaults(func=_engines)

    p_templates = motion.add_parser("templates", help="List templates for a motion engine")
    p_templates.add_argument("engine", help="Motion engine name (e.g. filmstyles)")
    p_templates.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_templates.set_defaults(func=_templates)

    p_validate = motion.add_parser("validate", help="Validate a JSON spec against a motion engine")
    p_validate.add_argument("engine", help="Motion engine name")
    p_validate.add_argument("spec", metavar="SPEC_JSON", help="Path to spec JSON file (or - for stdin)")
    p_validate.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_validate.set_defaults(func=_validate)

    p_render = motion.add_parser("render", help="Render a JSON spec to a video file")
    p_render.add_argument("engine", help="Motion engine name")
    p_render.add_argument("spec", metavar="SPEC_JSON", help="Path to spec JSON file (or - for stdin)")
    p_render.add_argument("-o", "--output", required=True, metavar="OUT", help="Output video path (e.g. out.mp4)")
    p_render.add_argument("--json", action="store_true", help="Emit machine-readable JSON with ffprobe summary")
    p_render.set_defaults(func=_render)
