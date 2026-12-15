#!/usr/bin/env python3
"""Seed the local copyright-free Director music library from a YAML track list.

Usage:
    uv run python scripts/music_library_seed.py my_tracks.yaml
    uv run python scripts/music_library_seed.py my_tracks.yaml --library-dir /path/to/music_library --json

Copy `scripts/music_library_seed.example.yaml`, replace the placeholder URLs with verified
copyright-free tracks (YouTube Audio Library "No attribution required", CC0, CC-BY-4.0 with
attribution, Pixabay, or royalty-free channels with an explicit license URL), and run this script.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from video_studio import music_library as ml
from video_studio.config import get_settings


def _strip_quotes(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        return s[1:-1]
    return s


def _strip_inline_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double and (idx == 0 or line[idx - 1].isspace()):
            return line[:idx].rstrip()
    return line.rstrip()


def _parse_scalar_or_inline_list(raw: str) -> Any:
    s = raw.strip()
    if not s:
        return ""
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_strip_quotes(part) for part in inner.split(",") if _strip_quotes(part)]
    return _strip_quotes(s)


def _fallback_parse_yaml(text: str) -> list[dict[str, Any]]:
    """Minimal stdlib YAML parser for a list of track mappings (or `tracks:` followed by a list)."""
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    active_list_key: str | None = None

    for raw_line in text.splitlines():
        line = _strip_inline_comment(raw_line)
        if not line.strip():
            continue
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)

        if indent == 0 and stripped.startswith("tracks:"):
            active_list_key = None
            continue

        if stripped.startswith("- "):
            item_body = stripped[2:].strip()
            # Nested list item under an active list key (e.g. `mood:\n  - curious`)
            if current is not None and active_list_key is not None and ":" not in item_body:
                vals = current.setdefault(active_list_key, [])
                if isinstance(vals, list):
                    vals.append(_strip_quotes(item_body))
                continue

            # New track entry mapping
            current = {}
            entries.append(current)
            active_list_key = None
            if ":" in item_body:
                k, _, v = item_body.partition(":")
                key = k.strip()
                val = _parse_scalar_or_inline_list(v)
                if val == "":
                    current[key] = []
                    active_list_key = key
                else:
                    current[key] = val
            continue

        if current is not None and ":" in stripped:
            k, _, v = stripped.partition(":")
            key = k.strip()
            val = _parse_scalar_or_inline_list(v)
            if val == "":
                current[key] = []
                active_list_key = key
            else:
                current[key] = val
                active_list_key = None

    return entries


def load_seed_yaml(yaml_path: Path) -> list[dict[str, Any]]:
    """Load track seed entries from a YAML file (uses PyYAML when installed, else stdlib parser)."""
    text = Path(yaml_path).read_text(encoding="utf-8")
    data: Any
    try:
        import yaml  # type: ignore[import-untyped]

        data = yaml.safe_load(text)
    except ImportError:
        data = _fallback_parse_yaml(text)

    if data is None:
        return []
    if isinstance(data, dict) and isinstance(data.get("tracks"), list):
        items = data["tracks"]
    elif isinstance(data, list):
        items = data
    else:
        raise ml.MusicLibraryValidationError(
            "Seed YAML must be a list of track objects or a mapping with a 'tracks' list."
        )

    out: list[dict[str, Any]] = []
    for idx, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ml.MusicLibraryValidationError(f"Seed entry #{idx} must be a mapping")
        out.append(item)
    return out


def seed_library(
    yaml_path: Path,
    *,
    library_dir: Path | None = None,
    dry_run: bool = False,
    continue_on_error: bool = False,
) -> dict[str, Any]:
    """Validate and add every track entry from `yaml_path` into `library_dir`."""
    entries = load_seed_yaml(yaml_path)
    target_dir = ml.resolve_library_dir(get_settings(), explicit=library_dir)
    added: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for idx, entry in enumerate(entries, 1):
        url = str(entry.get("url") or entry.get("source_url") or "").strip()
        license_id = str(entry.get("license") or entry.get("license_id") or "").strip() or None
        attribution = str(entry.get("attribution") or "").strip()
        mood = entry.get("mood")
        title = str(entry.get("title") or "").strip() or None
        channel = str(entry.get("channel") or "").strip() or None
        license_url = str(entry.get("license_url") or "").strip()
        license_text = str(entry.get("license_text") or "").strip()
        content_id_risk = str(entry.get("content_id_risk") or "").strip()
        raw_bpm = entry.get("bpm")
        bpm = float(raw_bpm) if raw_bpm not in (None, "") else None

        try:
            clean_url = ml.validate_source_url(url)
            lic = ml.validate_license(
                license_id,
                attribution=attribution,
                license_url=license_url,
                license_text=license_text,
            )
            mood_tags = ml.parse_mood_tags(mood)
            if dry_run:
                added.append(
                    {
                        "index": idx,
                        "source_url": clean_url,
                        "license_id": lic["license_id"],
                        "attribution": lic["attribution"],
                        "mood": mood_tags or ["documentary"],
                        "downloader": "curl" if ml.is_direct_audio_url(clean_url) else "yt-dlp",
                        "dry_run": True,
                    }
                )
            else:
                rec = ml.add_track(
                    target_dir,
                    clean_url,
                    license_id=lic["license_id"],
                    attribution=lic["attribution"],
                    mood=mood_tags,
                    title=title,
                    channel=channel,
                    license_url=lic["license_url"],
                    license_text=lic["license_text"],
                    content_id_risk=content_id_risk,
                    bpm=bpm,
                )
                added.append(rec.to_dict())
        except (ml.MusicLibraryError, ValueError) as exc:
            err = {"index": idx, "url": url, "error": str(exc)}
            errors.append(err)
            if not continue_on_error:
                break

    return {
        "ok": len(errors) == 0,
        "library_dir": str(target_dir),
        "yaml_path": str(yaml_path),
        "dry_run": dry_run,
        "total_entries": len(entries),
        "added_count": len(added),
        "error_count": len(errors),
        "added": added,
        "errors": errors,
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="music_library_seed.py",
        description="Seed the local copyright-free Director music library from a YAML file.",
    )
    p.add_argument("yaml_file", type=Path, help="YAML file listing tracks (url, license, attribution, mood)")
    p.add_argument(
        "--library-dir",
        dest="library_dir",
        type=Path,
        default=None,
        help="Target VS_MUSIC_LIBRARY_DIR (defaults to Settings / VS_MUSIC_LIBRARY_DIR)",
    )
    p.add_argument("--dry-run", dest="dry_run", action="store_true", help="Validate YAML entries without downloading")
    p.add_argument(
        "--continue-on-error",
        dest="continue_on_error",
        action="store_true",
        help="Continue processing remaining tracks if one fails",
    )
    p.add_argument("--json", dest="as_json", action="store_true", help="Print one JSON result document on stdout")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = seed_library(
            args.yaml_file,
            library_dir=args.library_dir,
            dry_run=bool(args.dry_run),
            continue_on_error=bool(args.continue_on_error),
        )
    except (OSError, ml.MusicLibraryError, ValueError) as exc:
        if args.as_json:
            sys.stderr.write(json.dumps({"error": str(exc), "type": type(exc).__name__}) + "\n")
        else:
            sys.stderr.write(f"error: {exc}\n")
        return 1

    if args.as_json:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        sys.stdout.write(
            f"Seeded {report['added_count']}/{report['total_entries']} track(s) into {report['library_dir']} "
            f"(errors={report['error_count']})\n"
        )
        for err in report["errors"]:
            sys.stderr.write(f"  entry #{err['index']} ({err['url']}): {err['error']}\n")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
