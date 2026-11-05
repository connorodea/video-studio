"""AnimationUnlimited — topic in, finished faceless YouTube video out.

au make "the moment you know it's already done"
au make "..." --minutes 3 --backend preview      # quick test, no OpenToonz
au make "..." --backend remote                    # OpenToonz in Docker on the render host (see docs/OPENTOONZ_SERVER.md)
au make "Signs You ..." --format long_listicle --chapters 12
au render out/<slug>                              # re-render an existing storyboard
au ideas -n 10 > topics.txt                       # the director proposes novel topics
au batch topics.txt --backend preview             # one video per line, keeps going past failures
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import batch, captions, cards, finish, formats, media, providers, remote, render, timeline
from . import motion as mo
from .director import Director
from .env import get as env_get

GAP = 0.6  # seconds of silence after each beat


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "video"


def plan(a, fmt: dict, topic: str) -> Path:
    work = Path(a.out) / slug(topic)
    work.mkdir(parents=True, exist_ok=True)
    beats = round(fmt["target_minutes"] * 60 / fmt["seconds_per_image"])
    budget = a.max_images or beats + 4
    price, verified = providers.image_price()
    cost = f"≈${budget * price:.2f}{'' if verified else ', unverified'}" if price else "price unknown"
    print(
        f"[1/4] director: {fmt['name']}, {fmt['target_minutes']} min, ~{beats} beats, "
        f"image budget {budget} ({cost}; {providers.image_provider()})"
    )
    script = Path(a.script).read_text() if getattr(a, "script", None) else None
    sb = Director(
        fmt, work, budget, **({"plan_edit": True} if getattr(a, "finisher", "ffmpeg") == "resolve" else {})
    ).run(topic, script)
    sb["format"] = fmt["name"]
    (work / "storyboard.json").write_text(json.dumps(sb, indent=2))
    from .spec import convert  # the same run as a validated production spec, next to the storyboard

    spec = convert.storyboard_to_spec(sb, fmt, topic, models=convert.models_used(), source="director")
    (work / "production.json").write_text(spec.model_dump_json(indent=2, by_alias=True, exclude_none=True))
    return work


def finisher_kw(a) -> dict:
    """Only name the finisher when it is not the default, so the ffmpeg path keeps its old call shape."""
    return {"finisher": a.finisher} if getattr(a, "finisher", "ffmpeg") != "ffmpeg" else {}


def silence(seconds: float, out: Path) -> Path:
    media.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-t",
            f"{seconds:.3f}",
            str(out),
        ]
    )
    return out


def localize(sb: dict, work: Path) -> dict:
    """A storyboard written on another machine names images by absolute path; find them in work/images."""

    def here(p: str) -> str:
        return p if Path(p).exists() else str(work / "images" / Path(p).name)

    for b in sb["beats"]:
        b["image"] = here(b["image"])
    if sb.get("key_art"):
        sb["key_art"] = here(sb["key_art"])
    return sb


def produce(
    work: Path,
    fmt: dict,
    backend: str,
    tts_engine: str,
    music: str | None,
    looks: dict | None = None,
    finisher: str = "ffmpeg",
) -> Path:
    """`looks` = {"lut", "overlay", "skip"} from the command line (see finish.py); `finisher` = ffmpeg | resolve."""
    sb = localize(json.loads((work / "storyboard.json").read_text()), work)
    segs = timeline.build(sb, fmt, work)
    gap = fmt.get("audio", {}).get("sentence_pause_s", GAP)
    (work / "audio").mkdir(exist_ok=True)
    wavs, nb = [], 0
    for i, sg in enumerate(segs):
        if sg["kind"] != "beat":  # cards are silent: music only
            wavs.append(silence(sg["seconds"], work / "audio" / f"card_{i:03}.wav"))
            continue
        nb += 1
        wav = work / "audio" / f"vo_{nb:02}.wav"
        if not wav.exists():
            media.tts(sg["narration"], wav, fmt, tts_engine)
        sg["voiced"] = media.duration(wav)
        sg["seconds"] = max(sg["voiced"] + gap, float(sg.get("hold") or 0))  # spec beat `seconds` is a minimum hold
        padded = work / "audio" / f"vo_{nb:02}_pad.wav"
        media.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(wav),
                "-af",
                f"apad=pad_dur={sg['seconds'] - sg['voiced']:.3f}",
                str(padded),
            ]
        )
        wavs.append(padded)
    timeline.starts(segs)
    music = finish.music_for(fmt, music)
    lst = work / "audio" / "list.txt"
    lst.write_text("".join(f"file '{w.resolve()}'\n" for w in wavs))
    voice = work / "voice.wav"
    media.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(voice)]
    )
    print(f"[2/4] voiceover: {sum(s['seconds'] for s in segs) / 60:.1f} min ({len(segs) - nb} cards)")

    if backend == "remote":  # animate, mux and render on the render host; the video comes back here
        print(f"[3/4] rendering remotely on {remote.conf()['AU_REMOTE_HOST']}")
        final = remote.render(work, work / f"{slug(sb['title'])}.mp4", fmt, tts_engine, music)
        print(f"[4/4] done: {final}\n      upload metadata: {work / 'youtube.json'}")
        return final

    frames = mo.frames_per_beat([s["seconds"] for s in segs])
    print(f"[3/4] animating with {backend}")
    if env_get("AU_LAYERS", "1") != "0":  # split each beat's picture into depth layers (local ONNX models)
        render.layerize(segs, work)
    silent = (render.opentoonz if backend == "opentoonz" else render.preview)(
        segs, frames, work, spec=fmt.get("particles")
    )
    looks = looks or {}
    ffmpeg_finish = lambda pic: (
        pic if looks.get("skip") else finish.apply(pic, segs, fmt, work, looks.get("lut"), looks.get("overlay"))
    )
    if finisher == "resolve":  # picture graded and assembled in DaVinci Resolve; ffmpeg finisher if it is unavailable
        from .resolve import finisher as resolve_finisher

        silent, music = resolve_finisher.picture_or_fallback(
            work, fmt, sb, segs, silent, voice, music, fallback=ffmpeg_finish
        )
    else:
        silent = ffmpeg_finish(silent)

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
    print(f"[4/4] done: {final}\n      thumbnail: {thumb}\n      upload metadata: {work / 'youtube.json'}")
    return final


def make_one(a, topic: str) -> Path | None:
    """Direct and produce one video for `topic` (the work shared by `make` and `batch`)."""
    fmt = formats.size(formats.load(a.format), a.minutes, a.chapters)
    work = plan(a, fmt, topic)
    if a.plan_only:
        print(f"storyboard ready: {work / 'storyboard.json'}")
        return None
    return produce(work, fmt, a.backend, a.tts, a.music, looks(a), **finisher_kw(a))


def looks(a) -> dict:
    return {"lut": a.lut, "overlay": a.overlay, "skip": a.no_finish}


def _pipeline_args(q) -> None:
    q.add_argument("--format", default=formats.DEFAULT, help="preset name or path to a format JSON")
    q.add_argument("--backend", choices=["opentoonz", "preview", "remote"], default="opentoonz")
    q.add_argument("--tts", choices=["auto", "openai", "studio", "say"], default="auto")
    q.add_argument(
        "--music", help="background music file (looped, ducked under the voice); default: the library's pick"
    )
    q.add_argument("--lut", help=".cube file or library LUT name (default: the format's pick)")
    q.add_argument("--overlay", help="grain/dust overlay video or library overlay name (default: the format's pick)")
    q.add_argument("--no-finish", action="store_true", help="skip LUT, overlay and transition clips")
    q.add_argument(
        "--finisher",
        choices=["ffmpeg", "resolve"],
        default="ffmpeg",
        help="resolve = grade and assemble the picture in DaVinci Resolve Studio (falls back to ffmpeg)",
    )
    q.add_argument("--out", default="out")


def _make_args(q) -> None:
    q.add_argument("--minutes", type=float, help="override the format's length")
    q.add_argument("--chapters", type=int, help="chapter count N (chapter formats only)")
    q.add_argument("--max-images", type=int, help="hard cap on generated images per video (cost guard)")
    q.add_argument("--plan-only", action="store_true", help="stop after the storyboard + images")


def main(argv: list[str] | None = None) -> int:
    raw = sys.argv[1:] if argv is None else argv
    if raw[:1] == ["plan"]:  # thin hook: the planner package owns its parser
        from .planner.cli import main as plan_main

        return plan_main(raw[1:])
    if raw[:1] == ["assets"]:  # thin hook: the asset library owns its parser
        from .assets import main as assets_main

        return assets_main(raw[1:])
    if raw[:1] == ["spec"]:  # thin hook: the spec package owns its parser
        from .spec.cli import main as spec_main

        return spec_main(raw[1:])
    if raw[:1] in (["finish"], ["resolve"]):  # thin hook: the resolve package owns these parsers
        from .resolve.cli import main as resolve_main

        return resolve_main(raw)
    p = argparse.ArgumentParser(prog="au", description="AI-directed faceless YouTube videos, animated in OpenToonz.")
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("make", help="direct, animate and render one video")
    m.add_argument("topic")
    m.add_argument("--script", help="use this narration verbatim instead of letting the director write it")
    _make_args(m)
    sub.add_parser("assets", help="the editing-asset library: scan, list, show (au assets --help)")
    sub.add_parser("spec", help="production spec: new, validate, render, export OTIO/FCPXML (au spec --help)")
    sub.add_parser("plan", help="content-planning assistant on the OpenAI Agents API (au plan --help)")
    r = sub.add_parser("render", help="voice + animate + render an existing storyboard folder")
    r.add_argument("work")
    b = sub.add_parser("batch", help="make one video per line of a topics file; keeps going past failures")
    b.add_argument("topics", help="text file, one topic per line (# starts a comment)")
    b.add_argument("--force", action="store_true", help="remake topics whose video already exists")
    _make_args(b)
    i = sub.add_parser("ideas", help="have the director propose novel topics, one per line on stdout")
    i.add_argument("--format", default=formats.DEFAULT)
    i.add_argument("-n", type=int, default=10, help="how many topics")
    i.add_argument("--out", default="out", help="folder of finished videos whose titles are avoided")
    i.add_argument("--write", help="also append the topics to this file (a topics file for `au batch`)")
    for q in (m, r, b):
        _pipeline_args(q)
    a = p.parse_args(argv)
    try:
        if a.cmd == "make":
            make_one(a, a.topic)
        elif a.cmd == "render":
            produce(Path(a.work), formats.load(a.format), a.backend, a.tts, a.music, looks(a), **finisher_kw(a))
        elif a.cmd == "batch":
            topics = batch.read_topics(Path(a.topics))
            if not topics:
                raise RuntimeError(f"no topics in {a.topics}")
            a.script = None

            def one(topic: str):
                work = Path(a.out) / slug(topic)
                if not a.force and (work / "youtube.json").exists():
                    raise batch.SkipTopic(f"already made: {work}")
                return make_one(a, topic)

            _, n = batch.run(topics, one, Path(a.out))
            return 1 if n["failed"] else 0
        else:
            found = batch.ideas(formats.load(a.format), a.n, Path(a.out), log=lambda m: print(m, file=sys.stderr))
            print("\n".join(found))
            if a.write and found:
                with open(a.write, "a") as f:
                    f.write("\n".join(found) + "\n")
            if len(found) < a.n:
                print(f"au: only {len(found)} of {a.n} topics were usable", file=sys.stderr)
                return 1
    except Exception as e:
        print(f"au: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
