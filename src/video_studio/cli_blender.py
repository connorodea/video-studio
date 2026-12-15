"""`video-studio blender shot | status | list | download | check`: headless Blender 3D loops CLI.

Whop-style agent-friendly CLI wrapping `/v1/blender/*` over `Client`:
- Every command calls the real HTTP API via `Client` (zero local DB shortcuts).
- Every command supports `--json` (one valid JSON document on stdout, nothing else).
- Never prompts when `--yes` / `--no-input` / `--json` / non-TTY is active.
- Exits with semantic non-zero codes on error or failed QA checks.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from video_studio.cli import subcommands

ASPECTS: tuple[str, ...] = ("9:16", "16:9", "1:1")
QUALITIES: tuple[str, ...] = ("proxy", "final")
ENGINES: tuple[str, ...] = ("auto", "eevee", "cycles", "workbench")
SUBJECT_KINDS: tuple[str, ...] = (
    "kinetic_sculpture",
    "monolith",
    "orbital_rings",
    "prism_array",
    "studio_product",
    "custom",
)
CAMERA_MOVES: tuple[str, ...] = ("orbit", "dolly", "reveal", "crane", "push_pull", "figure_eight", "static")
REMOTES: tuple[str, ...] = ("local", "colab")
DEFAULT_ALL_FILES: tuple[str, ...] = (
    "output.mp4",
    "breakdown.mp4",
    "scene.blend",
    "render_settings.json",
    "credits.json",
    "verify.json",
    "seam_start.png",
    "seam_end.png",
)
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})


def _fail(exc: BaseException | str, args: argparse.Namespace) -> int:
    from video_studio import cli_output

    return cli_output.emit_error(exc if isinstance(exc, BaseException) else RuntimeError(str(exc)), args=args)


def _parse_asset_arg(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("{"):
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("--asset JSON value must be an object")
        return parsed
    parts = [p.strip() for p in text.split("|")]
    if len(parts) < 3:
        raise ValueError(
            "--asset must be JSON or 'name|license_id|https://source_url[|attribution[|role]]' "
            "(allowed licenses: cc0, cc-by-4.0)"
        )
    out: dict[str, Any] = {
        "name": parts[0],
        "license_id": parts[1],
        "source_url": parts[2],
        "attribution": parts[3] if len(parts) >= 4 else "",
    }
    if len(parts) >= 5 and parts[4]:
        out["role"] = parts[4]
    return out


def _load_spec_body(args: argparse.Namespace) -> dict[str, Any]:
    body: dict[str, Any] = {}
    spec_src = getattr(args, "spec", None)
    if spec_src:
        if spec_src == "-":
            raw_text = sys.stdin.read()
        else:
            path = Path(str(spec_src).removeprefix("@")).expanduser()
            if not path.is_file():
                raise FileNotFoundError(f"spec file not found: {path}")
            raw_text = path.read_text(encoding="utf-8")
        loaded = json.loads(raw_text)
        if not isinstance(loaded, dict):
            raise ValueError("--spec must contain a JSON object")
        body.update(loaded)

    if getattr(args, "subject", None) is not None:
        body["subject"] = args.subject
    if getattr(args, "action", None) is not None:
        body["action"] = args.action
    if getattr(args, "mood", None) is not None:
        body["mood"] = args.mood
    if getattr(args, "subject_kind", None) is not None:
        body["subject_kind"] = args.subject_kind
    if getattr(args, "camera_move", None):
        body["camera_moves"] = [{"move": m} for m in args.camera_move]
    if getattr(args, "aspect", None) is not None:
        body["aspect"] = args.aspect
    if getattr(args, "duration", None) is not None:
        body["duration_s"] = args.duration
    if getattr(args, "fps", None) is not None:
        body["fps"] = args.fps
    if getattr(args, "loop", None) is not None:
        body["loop"] = bool(args.loop)
    if getattr(args, "quality", None) is not None:
        body["quality"] = args.quality
    if getattr(args, "engine", None) is not None:
        body["engine"] = args.engine
    if getattr(args, "samples", None) is not None:
        body["samples"] = args.samples
    if getattr(args, "seed", None) is not None:
        body["seed"] = args.seed
    if getattr(args, "start_frame", None) is not None:
        body["start_frame"] = args.start_frame
    if getattr(args, "shutter_handles", None) is not None:
        body["shutter_handles"] = args.shutter_handles
    if getattr(args, "breakdown", False):
        body["breakdown"] = True
    if getattr(args, "asset", None):
        assets = list(body.get("assets") or [])
        for raw_asset in args.asset:
            assets.append(_parse_asset_arg(raw_asset))
        body["assets"] = assets

    if "subject" not in body or "action" not in body:
        raise ValueError("supply --spec <file.json> or both --subject and --action")
    return body


def _emit_job(job: dict[str, Any], args: argparse.Namespace, *, title: str | None = None) -> None:
    from rich.table import Table

    from video_studio import cli, cli_output

    def _human() -> None:
        t = Table(title=title or f"Blender Shot {job.get('id', '')}", show_header=False)
        t.add_column("field", style="bold")
        t.add_column("value")
        t.add_row("id", str(job.get("id", "—")))
        t.add_row("status", str(job.get("status", "—")))
        t.add_row("stage", str(job.get("stage") or "—"))
        t.add_row("topic", str(job.get("topic") or "—"))
        plan = job.get("plan")
        if isinstance(plan, dict):
            t.add_row(
                "frames",
                f"render {plan.get('render_start_frame')}..{plan.get('render_end_frame')}, "
                f"export {plan.get('export_start_frame')}..{plan.get('export_end_frame')} "
                f"({plan.get('export_frame_count')} @ {plan.get('fps')}fps)",
            )
        verify = job.get("verify")
        if isinstance(verify, dict):
            t.add_row("qa_ok", str(verify.get("ok")))
        files = job.get("files")
        if isinstance(files, dict) and files:
            t.add_row("files", ", ".join(sorted(files.keys())))
        if job.get("error"):
            t.add_row("error", str(job["error"]))
        cli._console().print(t)

    cli_output.emit(job, _human, args=args, quiet_value=str(job.get("id", "")))


def _shot(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        body = _load_spec_body(args)
    except (OSError, ValueError) as exc:
        return _fail(exc, args)

    if getattr(args, "remote", None) is not None:
        body["remote"] = args.remote

    idempotency_key = getattr(args, "idempotency_key", None)
    try:
        client = cli._client()
        job = client.blender_create_shot(body, idempotency_key=idempotency_key)
        job_id = str(job["id"])
        if args.wait:
            poll_s = max(0.2, float(args.poll_interval))
            while job.get("status") not in TERMINAL_STATUSES:
                job = client.blender_get_shot(job_id, wait_s=min(25, int(max(1, round(poll_s)))))
                if job.get("status") not in TERMINAL_STATUSES:
                    time.sleep(min(poll_s, 1.0))
        downloaded: dict[str, str] = {}
        if args.download_dir and job.get("status") == "succeeded":
            target_dir = Path(args.download_dir).expanduser()
            avail = sorted((job.get("files") or {}).keys()) or ["output.mp4"]
            for fname in avail:
                dest = target_dir / fname
                if dest.exists() and not args.yes:
                    return _fail(f"output already exists: {dest} (pass --yes to overwrite)", args)
                saved = client.blender_download_file(job_id, fname, dest)
                downloaded[fname] = str(saved)
    except ClientError as exc:
        return _fail(exc, args)
    except OSError as exc:
        return _fail(exc, args)

    if downloaded:
        job = {**job, "downloaded": downloaded}
    _emit_job(job, args, title=f"Blender 3D Shot {job.get('id', '')}")
    if args.wait and job.get("status") in {"failed", "cancelled"}:
        return cli_output.EXIT_ERROR
    return 0


def _status(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        client = cli._client()
        if args.job_id:
            data = client.blender_get_shot(args.job_id, wait_s=args.wait_s)
            _emit_job(data, args)
            return 0
        info = client.blender_status()
    except ClientError as exc:
        return _fail(exc, args)

    def _human() -> None:
        t = Table(title="Headless Blender 3D Status", show_header=False)
        t.add_column("field", style="bold")
        t.add_column("value")
        t.add_row("available", "yes" if info.get("available") else "no")
        t.add_row("version", str(info.get("version") or "—"))
        t.add_row("binary", str(info.get("binary") or "—"))
        t.add_row("remote_mode", str(info.get("remote_mode") or "local"))
        t.add_row("plan", str(info.get("plan") or "—"))
        t.add_row("max_frames", str(info.get("max_frames") or "—"))
        t.add_row("license", str(info.get("license") or "—"))
        cli._console().print(t)

    cli_output.emit(info, _human, args=args, quiet_value=str(info.get("version") or ""))
    return 0


def _list(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        rows = cli._client().blender_list_shots(limit=args.limit, before=args.before)
    except ClientError as exc:
        return _fail(exc, args)

    cli_output.emit_table(
        rows,
        ("id", "status", "stage", "topic", "created_at"),
        lambda r: (
            str(r.get("id", "")),
            str(r.get("status", "")),
            str(r.get("stage") or "—"),
            str(r.get("topic") or "")[:48],
            str(r.get("created_at") or ""),
        ),
        id_key="id",
        args=args,
    )
    return 0


def _download(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    job_id = args.job_id
    try:
        client = cli._client()
        downloaded: dict[str, str] = {}
        if args.all:
            shot = client.blender_get_shot(job_id)
            names = sorted((shot.get("files") or {}).keys())
            if not names:
                names = ["output.mp4"]
            out_dir = Path(args.out or f"./blender-{job_id}").expanduser()
            for fname in names:
                dest = out_dir / fname
                if dest.exists() and not args.yes:
                    return _fail(f"output already exists: {dest} (pass --yes to overwrite)", args)
                saved = client.blender_download_file(job_id, fname, dest)
                downloaded[fname] = str(saved)
        else:
            fname = args.file
            dest = Path(args.out).expanduser() if args.out else Path(fname)
            if dest.is_dir():
                dest = dest / fname
            if dest.exists() and not args.yes:
                return _fail(f"output already exists: {dest} (pass --yes to overwrite)", args)
            saved = client.blender_download_file(job_id, fname, dest)
            downloaded[fname] = str(saved)
    except ClientError as exc:
        return _fail(exc, args)
    except OSError as exc:
        return _fail(exc, args)

    payload = {"job_id": job_id, "files": downloaded}

    def _human() -> None:
        for fname, saved_path in downloaded.items():
            cli._console().print(f"blender download: {fname} -> {saved_path}")

    cli_output.emit(payload, _human, args=args, quiet_value="\n".join(downloaded.values()))
    return 0


def _check(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli, cli_output
    from video_studio.client import ClientError

    try:
        client = cli._client()
        if args.job_id:
            data = client.blender_get_shot_check(args.job_id)
            mode = "job_qa"
        else:
            spec_body = _load_spec_body(args)
            payload: dict[str, Any] = {"spec": spec_body}
            if getattr(args, "remote", None) is not None:
                payload["remote"] = args.remote
            data = client.blender_check_spec(payload)
            mode = "preflight"
    except ClientError as exc:
        return _fail(exc, args)
    except (OSError, ValueError) as exc:
        return _fail(exc, args)

    ok = bool(data.get("ok", True))

    def _human() -> None:
        t = Table(title=f"Blender Check ({mode})", show_header=False)
        t.add_column("field", style="bold")
        t.add_column("value")
        t.add_row("ok", "PASS" if ok else "FAIL")
        if mode == "preflight":
            res = data.get("resolution") or []
            if len(res) == 2:
                t.add_row("resolution", f"{res[0]}x{res[1]}")
            t.add_row("engine", str(data.get("engine_preference") or "auto"))
            t.add_row("samples", str(data.get("samples") or "—"))
            plan = data.get("plan") or {}
            t.add_row(
                "loop_plan",
                f"render {plan.get('render_start_frame')}..{plan.get('render_end_frame')}, "
                f"export {plan.get('export_start_frame')}..{plan.get('export_end_frame')} "
                f"(seam {plan.get('seam_start_frame')} vs {plan.get('seam_end_frame')})",
            )
        else:
            seam = data.get("seam_check") or {}
            movie = data.get("movie_check") or {}
            if seam:
                t.add_row(
                    "seam_check",
                    f"passed={seam.get('passed')} pixel_mae={seam.get('pixel_mae')} "
                    f"transform_diff={seam.get('max_transform_diff')}",
                )
            if movie:
                t.add_row(
                    "movie_check",
                    f"passed={movie.get('passed')} {movie.get('width')}x{movie.get('height')} "
                    f"@ {movie.get('fps')}fps ({movie.get('frame_count')} frames, "
                    f"{movie.get('color_range')}/{movie.get('color_space')})",
                )
        cli._console().print(t)

    cli_output.emit(data, _human, args=args, quiet_value="ok" if ok else "fail")
    return 0 if ok else cli_output.EXIT_ERROR


def _add_spec_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--spec", help="Path to a ShotSpec JSON file (or '-' for stdin)")
    p.add_argument("--subject", help="Primary 3D hero subject description")
    p.add_argument("--action", help="Primary motion or visual event description")
    p.add_argument("--mood", help="Lighting/color mood (cinematic, minimal, dramatic, warm, cool, neon, editorial)")
    p.add_argument("--subject-kind", dest="subject_kind", choices=SUBJECT_KINDS, help="Procedural hero archetype")
    p.add_argument(
        "--camera-move",
        dest="camera_move",
        action="append",
        choices=CAMERA_MOVES,
        help="Camera rig move (repeatable)",
    )
    p.add_argument("--aspect", choices=ASPECTS, help="Aspect ratio: 9:16, 16:9, or 1:1")
    p.add_argument("--duration", type=float, help="Loop duration in seconds (0 < duration <= 30)")
    p.add_argument("--fps", type=int, help="Frames per second (1..60)")
    p.add_argument("--loop", action=argparse.BooleanOptionalAction, default=None, help="Seamless loop mode")
    p.add_argument("--quality", choices=QUALITIES, help="Render quality: proxy (EEVEE) or final (Cycles)")
    p.add_argument("--engine", choices=ENGINES, help="Explicit Blender render engine override")
    p.add_argument("--samples", type=int, help="Render sample count override")
    p.add_argument("--seed", type=int, help="Deterministic scene seed")
    p.add_argument("--start-frame", dest="start_frame", type=int, help="Cycle start frame F (default 1)")
    p.add_argument("--shutter-handles", dest="shutter_handles", type=int, help="Extra handle frames on both ends")
    p.add_argument("--breakdown", action="store_true", help="Also render synchronized 4-pass breakdown wipe reel")
    p.add_argument(
        "--asset",
        action="append",
        help="Asset credit JSON or 'name|license_id|https://url|attribution' (CC0 / CC-BY-4.0 only)",
    )
    p.add_argument("--remote", choices=REMOTES, help="Compute backend: local (default) or colab (owner-only)")


def register(sub: argparse._SubParsersAction) -> None:
    g = subcommands(
        sub,
        "blender",
        help="Headless Blender 3D cinematic loops: shot, status, list, download, check",
    )

    p = g.add_parser("shot", help="Queue a headless Blender 3D cinematic loop shot")
    _add_spec_flags(p)
    p.add_argument("--idempotency-key", dest="idempotency_key", help="Optional Idempotency-Key header")
    p.add_argument("--wait", action="store_true", help="Wait for the shot job to finish")
    p.add_argument("--poll-interval", dest="poll_interval", type=float, default=2.0, help="Polling interval seconds")
    p.add_argument("--download-dir", dest="download_dir", help="Download finished artifacts into this directory")
    p.add_argument("--yes", "-y", action="store_true", help="Overwrite existing downloaded files without prompting")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit one JSON document on stdout")
    p.set_defaults(func=_shot)

    p = g.add_parser("status", help="Show Blender engine status, or inspect one shot job by ID")
    p.add_argument("job_id", nargs="?", help="Optional Blender shot job UUID")
    p.add_argument("--wait-s", dest="wait_s", type=int, default=0, help="Long-poll seconds (0..30) when job_id is set")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit one JSON document on stdout")
    p.set_defaults(func=_status)

    p = g.add_parser("list", help="List this tenant's Blender 3D shot jobs")
    p.add_argument("--limit", type=int, default=20, help="Maximum jobs to return (1..100)")
    p.add_argument("--before", help="Optional ISO-8601 timestamp cursor")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit one JSON document on stdout")
    p.set_defaults(func=_list)

    p = g.add_parser("download", help="Download artifacts from a finished Blender 3D shot job")
    p.add_argument("job_id", help="Blender shot job UUID")
    p.add_argument("--file", default="output.mp4", help="Artifact filename (default: output.mp4)")
    p.add_argument("--all", action="store_true", help="Download all available artifacts for the shot")
    p.add_argument("--out", "-o", help="Output file path (or directory when --all is set)")
    p.add_argument("--yes", "-y", action="store_true", help="Overwrite existing output files without prompting")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit one JSON document on stdout")
    p.set_defaults(func=_download)

    p = g.add_parser("check", help="Validate a ShotSpec pre-flight or inspect a finished shot's seam/movie QA")
    p.add_argument("job_id", nargs="?", help="Optional finished Blender shot job UUID to inspect verify.json")
    _add_spec_flags(p)
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit one JSON document on stdout")
    p.set_defaults(func=_check)
