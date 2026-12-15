"""`video-studio music library add | list | remove-from-index | verify`: copyright-free background music library.

Calls the real HTTP API (`/v1/music/library/*`) via `Client` by default (or operates directly on
`VS_MUSIC_LIBRARY_DIR` when `--local` / `--library-dir` is explicitly requested), supports `--json`
(one JSON document on stdout, nothing else), never prompts when `--yes` / `--no-input` / `--json`
/ non-TTY is active, and exits with semantic non-zero codes on error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any


def _confirm_remove(prompt: str, args: argparse.Namespace) -> bool:
    from video_studio import cli_output

    if getattr(args, "yes", False) or cli_output.is_machine_output(args) or cli_output.is_no_input(args):
        return True
    if not sys.stdin.isatty():
        return True
    answer = input(f"{prompt} [y/N] ").strip().lower()
    return answer in ("y", "yes")


def _use_local(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "local", False) or getattr(args, "library_dir", None))


def _resolve_local_dir(args: argparse.Namespace) -> Path:
    from video_studio import music_library as ml
    from video_studio.config import get_settings

    explicit = getattr(args, "library_dir", None)
    if explicit:
        return ml.resolve_library_dir(explicit=explicit)
    return ml.resolve_library_dir(get_settings())


def _add(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio import music_library as ml
    from video_studio.client import ClientError

    mood_tags = ml.parse_mood_tags(args.mood)
    try:
        clean_url = ml.validate_source_url(args.source_url)
        ml.validate_license(
            args.license,
            attribution=args.attribution or "",
            license_url=args.license_url or "",
            license_text=args.license_text or "",
        )
    except ml.MusicLibraryValidationError as exc:
        return cli_output.emit_error(
            exc,
            args=args,
            code="validation_error",
            status=422,
        )

    if _use_local(args):
        try:
            rec = ml.add_track(
                _resolve_local_dir(args),
                clean_url,
                license_id=args.license,
                attribution=args.attribution or "",
                mood=mood_tags,
                title=args.title,
                channel=args.channel,
                license_url=args.license_url or "",
                license_text=args.license_text or "",
                content_id_risk=args.content_id_risk or "",
                bpm=args.bpm,
            )
            payload: dict[str, Any] = rec.to_dict()
        except ml.MusicLibraryValidationError as exc:
            return cli_output.emit_error(exc, args=args, code="validation_error", status=422)
        except ml.MusicLibraryError as exc:
            return cli_output.emit_error(exc, args=args, code="music_library_error")
    else:
        try:
            payload = cli._client().music_library_add(
                clean_url,
                license_id=args.license,
                attribution=args.attribution or "",
                mood=mood_tags,
                title=args.title,
                channel=args.channel,
                license_url=args.license_url or "",
                license_text=args.license_text or "",
                content_id_risk=args.content_id_risk or "",
                bpm=args.bpm,
            )
        except ClientError as exc:
            return cli_output.emit_error(exc, args=args)

    cli_output.emit(
        payload,
        lambda: cli_output.emit_success(
            f"Added music library track {payload['id']} ({payload['title']}, "
            f"{payload['duration_s']}s, {payload['bpm']} BPM, license={payload['license_id']})",
            args=args,
        ),
        args=args,
        quiet_value=str(payload["id"]),
    )
    return cli_output.EXIT_OK


def _list(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio import music_library as ml
    from video_studio.client import ClientError

    if _use_local(args):
        try:
            tracks = ml.list_tracks(
                _resolve_local_dir(args),
                mood=args.mood,
                license_id=args.license,
                q=args.q,
            )
            rows = [t.to_dict() for t in tracks]
        except ml.MusicLibraryError as exc:
            return cli_output.emit_error(exc, args=args, code="music_library_error")
    else:
        try:
            rows = cli._client().music_library_list(
                mood=args.mood,
                license_id=args.license,
                q=args.q,
            )
        except ClientError as exc:
            return cli_output.emit_error(exc, args=args)

    cli_output.emit_table(
        rows,
        ("id", "title", "license_id", "mood", "bpm", "duration_s", "loudness_lufs"),
        lambda r: (
            str(r["id"]),
            str(r["title"])[:36],
            str(r["license_id"]),
            ",".join(r.get("mood") or []),
            f"{float(r.get('bpm') or 0):.1f}",
            f"{float(r.get('duration_s') or 0):.1f}s",
            "" if r.get("loudness_lufs") is None else f"{float(r['loudness_lufs']):.1f}",
        ),
        title="Copyright-free music library tracks",
        empty_message=(
            "Music library is empty; add tracks with "
            "`video-studio music library add <url> --license <id> --mood <tags>`."
        ),
        id_key="id",
        args=args,
        raw_data=rows,
    )
    return cli_output.EXIT_OK


def _remove_from_index(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output
    from video_studio import music_library as ml
    from video_studio.client import ClientError

    if not _confirm_remove(f"Remove track {args.track_id} from music library index?", args):
        print("aborted", file=sys.stderr)
        return cli_output.EXIT_INTERRUPTED

    if _use_local(args):
        try:
            result = ml.remove_from_index(
                _resolve_local_dir(args),
                args.track_id,
                delete_audio=bool(args.delete_audio),
            )
        except ml.MusicLibraryNotFoundError as exc:
            return cli_output.emit_error(exc, args=args, code="not_found", status=404)
        except ml.MusicLibraryError as exc:
            return cli_output.emit_error(exc, args=args, code="music_library_error")
    else:
        try:
            result = cli._client().music_library_remove_from_index(
                args.track_id,
                delete_audio=bool(args.delete_audio),
            )
        except ClientError as exc:
            return cli_output.emit_error(exc, args=args)

    cli_output.emit(
        result,
        lambda: cli_output.emit_success(
            f"Removed track {result.get('track_id', args.track_id)} from music library index",
            args=args,
        ),
        args=args,
        quiet_value=str(result.get("track_id", args.track_id)),
    )
    return cli_output.EXIT_OK


def _verify(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli, cli_output
    from video_studio import music_library as ml
    from video_studio.client import ClientError

    if _use_local(args):
        try:
            report = ml.verify_library(_resolve_local_dir(args), track_id=args.track_id)
        except ml.MusicLibraryNotFoundError as exc:
            return cli_output.emit_error(exc, args=args, code="not_found", status=404)
        except ml.MusicLibraryError as exc:
            return cli_output.emit_error(exc, args=args, code="music_library_error")
    else:
        try:
            report = cli._client().music_library_verify(track_id=args.track_id)
        except ClientError as exc:
            return cli_output.emit_error(exc, args=args)

    def _human() -> None:
        t = Table(title=f"Music Library Verification ({report['library_dir']})")
        t.add_column("id")
        t.add_column("title")
        t.add_column("license_id")
        t.add_column("ok")
        t.add_column("problems")
        for item in report.get("tracks") or []:
            t.add_row(
                str(item["id"]),
                str(item["title"])[:36],
                str(item["license_id"]),
                "ok" if item["ok"] else "FAIL",
                "; ".join(item.get("problems") or []) or "—",
            )
        cli._console().print(t)
        cli._console().print(f"Summary: {report['valid_tracks']}/{report['total_tracks']} valid (ok={report['ok']})")

    cli_output.emit(report, _human, args=args, quiet_value="ok" if report.get("ok") else "fail")
    return cli_output.EXIT_OK if report.get("ok") else cli_output.EXIT_ERROR


def register(sub: argparse._SubParsersAction) -> None:
    from video_studio.cli import subcommands
    from video_studio.music_library import ALLOWED_LICENSE_IDS

    music_sub = subcommands(sub, "music")
    lib_parser = music_sub.add_parser(
        "library",
        help="Manage the local copyright-free Director background music library (VS_MUSIC_LIBRARY_DIR)",
    )
    g = lib_parser.add_subparsers(dest="music_library_cmd", required=True, metavar="COMMAND")

    p = g.add_parser("add", help="Download (yt-dlp/curl), normalize to 48 kHz, measure, and index a track")
    p.add_argument(
        "source_url",
        metavar="URL",
        help="Source track URL (YouTube URL via yt-dlp or direct audio file URL via curl)",
    )
    p.add_argument(
        "--license",
        default=None,
        help=f"Required license id: {', '.join(ALLOWED_LICENSE_IDS)}",
    )
    p.add_argument(
        "--attribution",
        default="",
        help="Attribution line (required for cc-by-4.0; copied into SOURCES.md and YouTube description)",
    )
    p.add_argument(
        "--mood",
        action="append",
        default=[],
        help="Mood tags (comma-separated or repeatable, e.g. --mood 'curious,investigative')",
    )
    p.add_argument("--title", default=None, help="Optional track title override")
    p.add_argument("--channel", default=None, help="Optional creator/channel override")
    p.add_argument(
        "--license-url",
        dest="license_url",
        default="",
        help="License terms URL (required for other-royalty-free)",
    )
    p.add_argument("--license-text", dest="license_text", default="", help="Optional license summary text")
    p.add_argument(
        "--content-id-risk",
        dest="content_id_risk",
        default="",
        help="Optional Content ID risk note",
    )
    p.add_argument("--bpm", type=float, default=None, help="Optional BPM override (otherwise measured)")
    p.add_argument("--local", action="store_true", help="Operate directly on VS_MUSIC_LIBRARY_DIR without HTTP server")
    p.add_argument(
        "--library-dir", dest="library_dir", default=None, help="Override VS_MUSIC_LIBRARY_DIR (implies --local)"
    )
    p.add_argument("--json", action="store_true", help="Machine JSON output")
    p.set_defaults(func=_add)

    p = g.add_parser("list", help="List copyright-free music library tracks")
    p.add_argument("--mood", default=None, help="Filter by mood tag(s)")
    p.add_argument("--license", default=None, help="Filter by license id")
    p.add_argument("--q", default=None, help="Filter by title, channel, mood, or attribution substring")
    p.add_argument("--local", action="store_true", help="Read directly from VS_MUSIC_LIBRARY_DIR without HTTP server")
    p.add_argument(
        "--library-dir", dest="library_dir", default=None, help="Override VS_MUSIC_LIBRARY_DIR (implies --local)"
    )
    p.add_argument("--json", action="store_true", help="Machine JSON output")
    p.set_defaults(func=_list)

    p = g.add_parser("remove-from-index", help="Remove a track record from the music library index")
    p.add_argument("track_id", help="Track id from `video-studio music library list`")
    p.add_argument("--delete-audio", dest="delete_audio", action="store_true", help="Also delete stored audio file")
    p.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt")
    p.add_argument("--local", action="store_true", help="Operate directly on VS_MUSIC_LIBRARY_DIR without HTTP server")
    p.add_argument(
        "--library-dir", dest="library_dir", default=None, help="Override VS_MUSIC_LIBRARY_DIR (implies --local)"
    )
    p.add_argument("--json", action="store_true", help="Machine JSON output")
    p.set_defaults(func=_remove_from_index)

    p = g.add_parser("verify", help="Verify audio files, SHA-256 checksums, 48 kHz format, and license compliance")
    p.add_argument("--track-id", dest="track_id", default=None, help="Verify a single track id")
    p.add_argument("--local", action="store_true", help="Verify directly in VS_MUSIC_LIBRARY_DIR without HTTP server")
    p.add_argument(
        "--library-dir", dest="library_dir", default=None, help="Override VS_MUSIC_LIBRARY_DIR (implies --local)"
    )
    p.add_argument("--json", action="store_true", help="Machine JSON output")
    p.set_defaults(func=_verify)
