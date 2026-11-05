"""The Resolve finisher: picture grading and assembly in DaVinci Resolve, audio and captions in ffmpeg.

`picture()` is what `au make --finisher resolve` calls from the pipeline; `finish_work()` is `au finish --with
resolve` on a folder that already has silent.mp4, voice.wav and a storyboard. If Resolve cannot be used the
caller keeps the ffmpeg finisher and the reason is printed, never swallowed.
"""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path

from .. import captions, cards, media, render, timeline
from . import connector, executor, library, planedit
from . import edl as edlmod

GAP = 0.6


def music_bed(music: str, fmt: dict, total: float, out: Path) -> tuple[Path, float]:
    """The music at its bed level with a fade-out, so Resolve's music track needs no gain control."""
    a = fmt.get("audio") or {}
    db = a.get("bed_db", -17)
    fade = min(4.0, total / 4)
    cut = min(media.duration(Path(music)), total)
    media.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(music),
            "-t",
            f"{cut:.3f}",
            "-af",
            f"volume={db}dB,afade=t=out:st={max(cut - fade, 0):.3f}:d={fade}",
            "-ar",
            "48000",
            str(out),
        ]
    )
    return out, media.duration(out)


def picture(
    work: Path,
    fmt: dict,
    sb: dict,
    segs: list[dict],
    silent: Path,
    voice: Path | None,
    music: str | None,
    *,
    lib: dict | None = None,
    session=None,
    log=print,
    execute=executor.execute,
) -> tuple[Path, str | None]:
    """Run the Resolve edit. Returns (graded picture, music path to mix). Raises connector.ResolveError if unusable."""
    lib = lib or library.load()
    request = sb.get("edit") or planedit.default(fmt)
    if not sb.get("edit"):
        log("      resolve: the director gave no plan_edit; using the format's asset tags")
    plan = planedit.resolve(request, lib, seed=f"{fmt.get('name', '')}:{sb.get('title', '')}")
    bad = plan["decisions"]["notes"]
    for n in bad:
        log(f"      resolve: {n}")
    music = music or plan["music"]
    out = work / "resolve"
    out.mkdir(exist_ok=True)
    total = segs[-1]["start"] + segs[-1]["seconds"]
    bed, bed_s = music_bed(music, fmt, total, out / "music_bed.wav") if music else (None, None)
    e = edlmod.build(
        sb,
        segs,
        plan,
        silent=str(silent),
        voice=str(voice) if voice else None,
        music=str(bed) if bed else None,
        music_seconds=bed_s,
        out_dir=out,
    )
    e.save(out / "edl.json")
    session = session or connector.connect()
    log(f"      resolve: {session.product} {session.version}; EDL {len(e.clips)} clips, {len(e.overlays)} overlays")
    video, notes = execute(session.resolve, e, log=log)
    for n in notes:
        log(f"      resolve note: {n}")
    (out / "run.json").write_text(
        json.dumps({"video": str(video), "notes": notes, "unverified": list(executor.UNVERIFIED)}, indent=1)
    )
    return video, music


def segments(work: Path, fmt: dict, sb: dict) -> list[dict]:
    """The voiced segments of an already-produced folder (same timing rules as cli.produce)."""
    segs = timeline.build(sb, fmt, work)
    gap = (fmt.get("audio") or {}).get("sentence_pause_s", GAP)
    nb = 0
    for sg in segs:
        if sg["kind"] != "beat":
            continue
        nb += 1
        wav = work / "audio" / f"vo_{nb:02}.wav"
        if not wav.exists():
            raise RuntimeError(f"{wav} is missing: run `au render {work}` once so the voiceover exists")
        sg["voiced"] = media.duration(wav)
        sg["seconds"] = sg["voiced"] + gap
    timeline.starts(segs)
    return segs


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "video"


def finish_work(
    work: Path, fmt: dict, music: str | None, *, use_resolve: bool = True, log=print, picture_fn=None
) -> Path:
    """`au finish WORK --with resolve`: Resolve picture, then voice + music + captions + thumbnail as `au render` does."""
    from .. import cli  # late: cli imports this package lazily

    sb = cli.localize(json.loads((work / "storyboard.json").read_text()), work)
    silent, voice = work / "silent.mp4", work / "voice.wav"
    for need in (silent, voice):
        if not need.exists():
            raise RuntimeError(f"{need} not found: finish works on a folder `au make` or `au render` already produced")
    segs = segments(work, fmt, sb)
    if use_resolve:
        silent, music = picture_or_fallback(work, fmt, sb, segs, silent, voice, music, log, picture_fn)
    else:
        silent = ffmpeg_finish(silent, segs, fmt, work, music, log)
    return master(work, fmt, sb, segs, silent, voice, music)


def ffmpeg_finish(silent: Path, segs: list[dict], fmt: dict, work: Path, music: str | None, log=print) -> Path:
    try:
        fin = importlib.import_module("video_studio.animation.finish")
    except ImportError:
        log("      finisher: no ffmpeg finisher in this build; picture left as rendered")
        return silent
    return fin.apply(silent, segs, fmt, work)


def master(work: Path, fmt: dict, sb: dict, segs: list[dict], silent: Path, voice: Path, music: str | None) -> Path:
    """Audio mix, phrase captions, chapter dips, thumbnail and youtube.json: the same tail as cli.produce."""
    cap, cues = fmt.get("captions") or {}, []
    if cap.get("enabled"):
        cues = captions.cues([s for s in segs if s["kind"] == "beat"], cap["words_min"], cap["words_max"])
        captions.srt(cues, work / "captions.srt", cap["case"])
    ch = fmt.get("chapters") or {}
    dips = [(s["start"], s["start"] + s["seconds"]) for s in segs if s["kind"] == "chapter"]
    final = render.mux(
        silent,
        voice,
        work / f"{slug(sb['title'])}.mp4",
        cues,
        cap,
        Path(music) if music else None,
        fmt.get("transition_seconds", 0.8),
        work,
        dips or None,
        (ch.get("fade_in_s", 0.6), ch.get("fade_out_s", 0.7)),
        fmt.get("audio"),
    )
    thumb = media.thumbnail(Path(sb["key_art"]), sb["thumbnail_text"], work / "thumbnail.png", fmt["thumbnail"])
    desc = sb.get("description", "")
    if rows := timeline.moments(segs, sb):
        desc = f"{desc}\n\n{cards.key_moments(rows)}".strip()
    (work / "youtube.json").write_text(
        json.dumps(
            {
                "title": sb["title"],
                "description": desc,
                "tags": sb.get("tags", []),
                "video": str(final),
                "thumbnail": str(thumb),
            },
            indent=2,
        )
    )
    return final


def picture_or_fallback(
    work: Path,
    fmt: dict,
    sb: dict,
    segs: list[dict],
    silent: Path,
    voice: Path | None,
    music: str | None,
    log=print,
    picture_fn=None,
    fallback=None,
) -> tuple[Path, str | None]:
    """The pipeline hook: Resolve if it can be used, otherwise the ffmpeg finisher, saying which."""
    try:
        out, music = (picture_fn or picture)(work, fmt, sb, segs, silent, voice, music, log=log)
        log("      finisher: DaVinci Resolve")
        return out, music
    except connector.ResolveError as e:
        log(
            f"      finisher: Resolve unavailable ({type(e).__name__}: {e})\n      finisher: keeping the ffmpeg finisher"
        )
        return (fallback(silent) if fallback else ffmpeg_finish(silent, segs, fmt, work, music, log)), music
