"""The long-form animated job: FilmFusion's worker runs the animation director and renderer for one topic.

A short-form job makes a 1080x1920 video from scenes; this one makes a 1920x1080 video from a format preset
(short_reflection, long_listicle). It writes the same downloads as every other job (output.mp4, captions.srt,
timeline.json, script.json, metadata.json), so the files, edit, publish and purge paths need no special case.
Intermediates go under <job>/work, which the job runner deletes once the job succeeds.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

from video_studio.config import Settings
from video_studio.render import RenderError

FORMATS = ("short_reflection", "long_listicle")
WIDTH, HEIGHT = 1920, 1080


class AnimationUnavailable(RenderError):
    """The server cannot make animated videos (off, or no director/image key). Retrying does not help."""

    retryable = False


class AnimationFailed(RenderError):
    retryable = False


def unavailable_reason(settings: Settings) -> str | None:
    """Why this server cannot take an animated job, or None when it can."""
    from . import images
    from .env import get as env_get

    if not settings.animation_enabled:
        return "animated videos are off on this server (VS_ANIMATION_ENABLED)"
    if not (env_get("OPENAI_API_KEY") or env_get("OPENROUTER_API_KEY")):
        return "animated videos need VS_OPENAI_API_KEY or VS_OPENROUTER_API_KEY for the director"
    if images.selected() != "openai" and not images.chain():
        return "animated videos need an image key: VS_REPLICATE_API_TOKEN, VS_FAL_API_KEY or VS_RUNWARE_API_KEY"
    return None


def sized_format(name: str, minutes: float | None, chapters: int | None, max_duration_ms: int) -> dict:
    """The format preset, shortened so the video fits the tenant's plan (its longest allowed video)."""
    from . import formats

    if name not in FORMATS:
        raise AnimationUnavailable(f"unknown animation format {name!r}; choose one of {', '.join(FORMATS)}")
    fmt = formats.load(name)
    sized = formats.size(fmt, minutes, chapters)
    longest = max_duration_ms / 60_000
    return formats.size(fmt, longest, chapters) if sized["target_minutes"] > longest else sized


def run_animated_job(
    topic: str,
    directory: Path,
    settings: Settings,
    opts: dict,
    *,
    on_stage: Callable[[str], None],
    is_cancelled: Callable[[], bool],
    on_progress: Callable[[float, str], None],
    max_duration_ms: int,
) -> dict:
    from video_studio.pipeline import Cancelled

    from . import cli
    from .env import load_settings_keys

    load_settings_keys()
    reason = unavailable_reason(settings)
    if reason:
        raise AnimationUnavailable(reason)
    fmt = sized_format(opts.get("format") or FORMATS[0], opts.get("minutes"), opts.get("chapters"), max_duration_ms)
    out = directory / "work" / "animation"
    script = None
    if opts.get("script"):
        script_file = directory / "work" / "narration.txt"
        script_file.parent.mkdir(parents=True, exist_ok=True)
        script_file.write_text(opts["script"])
        script = str(script_file)
    args = SimpleNamespace(out=str(out), max_images=settings.animation_max_images, script=script, finisher="ffmpeg")

    try:
        on_stage("director")
        on_progress(0.02, f"directing a {fmt['name']} video")
        work = cli.plan(args, fmt, topic)
        if is_cancelled():
            raise Cancelled()
        on_stage("render")
        on_progress(0.5, f"animating with {settings.animation_backend}")
        final = cli.produce(work, fmt, settings.animation_backend, "auto", None)
        if is_cancelled():
            raise Cancelled()
        on_stage("finish")
        return collect(work, final, directory, fmt)
    except (Cancelled, RenderError, OSError):
        raise
    except RuntimeError as exc:
        # Director, image and ffmpeg failures. Not retried: a retry would pay for the director and images again.
        raise AnimationFailed(str(exc)[:2000]) from exc


def collect(work: Path, final: Path, directory: Path, fmt: dict) -> dict:
    """Copy the finished video into the job directory under FilmFusion's file names and write its timeline."""
    from video_studio.render import probe
    from video_studio.timeline import Asset, Caption, Provenance, Timeline, VisualClip

    from .media import duration

    directory.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(final, directory / "output.mp4")
    srt = work / "captions.srt"
    (directory / "captions.srt").write_text(srt.read_text() if srt.is_file() else "")
    sb = json.loads((work / "storyboard.json").read_text())
    meta = json.loads((work / "youtube.json").read_text())
    duration_ms = max(1, round(duration(directory / "output.mp4") * 1000))

    images = directory / "images"
    images.mkdir(exist_ok=True)
    assets, items = [], []
    beats = [b for b in sb.get("beats", []) if b.get("image") and Path(b["image"]).is_file()]
    step = duration_ms // max(1, len(beats))
    for i, beat in enumerate(beats):
        src = Path(beat["image"])
        dst = images / f"beat_{i:03}{src.suffix or '.png'}"
        shutil.copyfile(src, dst)
        assets.append(
            Asset(
                id=f"beat{i}",
                kind="image",
                path=str(dst.relative_to(directory)),
                sha256=_sha256(dst),
                provenance=Provenance(source="animation-director", license="generated"),
            )
        )
        # Beat times are approximate (the cards between beats are not counted); the MP4 is the source of truth.
        items.append(VisualClip(asset_id=f"beat{i}", start_ms=i * step, duration_ms=max(1, step), motion="none"))
    for start, end, text in _srt_rows(directory / "captions.srt"):
        if 0 <= start < end <= duration_ms and text:
            items.append(Caption(text=text[:200], start_ms=start, duration_ms=end - start))
    timeline = Timeline(width=WIDTH, height=HEIGHT, fps=24, duration_ms=duration_ms, assets=assets, items=items)
    (directory / "timeline.json").write_text(timeline.model_dump_json(indent=2))

    sentences = [b["narration"] for b in sb.get("beats", []) if b.get("narration")]
    script = {
        "title": sb.get("title") or meta.get("title", ""),
        "sentences": sentences,
        "search_terms": meta.get("tags", []),
    }
    (directory / "script.json").write_text(json.dumps(script, indent=2))
    _write_metadata(directory, meta)
    storyboard = directory / "storyboard.json"
    storyboard.write_text(json.dumps(sb, indent=2))
    video = next(st for st in probe(directory / "output.mp4")["streams"] if st["codec_type"] == "video")
    return {
        "kind": "animated",
        "format": fmt["name"],
        "title": script["title"],
        "duration_ms": duration_ms,
        "size_bytes": (directory / "output.mp4").stat().st_size,
        "width": video["width"],
        "height": video["height"],
        "beats": len(beats),
    }


def _write_metadata(directory: Path, meta: dict) -> None:
    """metadata.json from the director's own title, description and tags; the job runner adds the cover."""
    from video_studio.metadata import DESCRIPTION_MAX, TITLE_MAX

    tags = [t for t in meta.get("tags", []) if isinstance(t, str) and t.strip()]
    hashtags = ["#" + "".join(w.capitalize() for w in t.split()) for t in tags][:15]
    data = {
        "title": (meta.get("title") or "Untitled video")[:TITLE_MAX],
        "description": (meta.get("description") or "")[:DESCRIPTION_MAX],
        "hashtags": hashtags,
        "source": "director",
        "medical": False,
    }
    (directory / "metadata.json").write_text(json.dumps(data, indent=2))


def _srt_rows(path: Path) -> list[tuple[int, int, str]]:
    def ms(stamp: str) -> int:
        hms, millis = stamp.strip().split(",")
        h, m, s = (int(x) for x in hms.split(":"))
        return ((h * 60 + m) * 60 + s) * 1000 + int(millis)

    rows = []
    for block in path.read_text().strip().split("\n\n"):
        lines = block.strip().splitlines()
        if len(lines) >= 3 and " --> " in lines[1]:
            a, b = lines[1].split(" --> ")
            rows.append((ms(a), ms(b), " ".join(lines[2:]).strip()))
    return rows


def _sha256(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()
