"""AnimationUnlimited — topic in, finished faceless YouTube video out.

  au make "the moment you know it's already done"
  au make "..." --minutes 3 --backend preview      # quick test, no OpenToonz
  au render out/<slug>                              # re-render an existing storyboard
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import captions, cards, formats, media, render, timeline
from . import motion as mo
from .director import Director

GAP = 0.6  # seconds of silence after each beat


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "video"


def plan(a, fmt: dict) -> Path:
    work = Path(a.out) / slug(a.topic)
    work.mkdir(parents=True, exist_ok=True)
    beats = round(fmt["target_minutes"] * 60 / fmt["seconds_per_image"])
    budget = a.max_images or beats + 4
    print(f"[1/4] director: {fmt['name']}, {fmt['target_minutes']} min, ~{beats} beats, "
          f"image budget {budget} (≈${budget * 0.08:.2f})")
    script = Path(a.script).read_text() if a.script else None
    sb = Director(fmt, work, budget).run(a.topic, script)
    sb["format"] = fmt["name"]
    (work / "storyboard.json").write_text(json.dumps(sb, indent=2))
    return work


def silence(seconds: float, out: Path) -> Path:
    media.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
               "-t", f"{seconds:.3f}", str(out)])
    return out


def produce(work: Path, fmt: dict, backend: str, tts_engine: str, music: str | None) -> Path:
    sb = json.loads((work / "storyboard.json").read_text())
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
        sg["seconds"] = sg["voiced"] + gap
        padded = work / "audio" / f"vo_{nb:02}_pad.wav"
        media.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-af", f"apad=pad_dur={gap}", str(padded)])
        wavs.append(padded)
    timeline.starts(segs)
    lst = work / "audio" / "list.txt"
    lst.write_text("".join(f"file '{w.resolve()}'\n" for w in wavs))
    voice = work / "voice.wav"
    media.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(voice)])
    print(f"[2/4] voiceover: {sum(s['seconds'] for s in segs) / 60:.1f} min ({len(segs) - nb} cards)")

    frames = mo.frames_per_beat([s["seconds"] for s in segs])
    print(f"[3/4] animating with {backend}")
    silent = (render.opentoonz if backend == "opentoonz" else render.preview)(
        segs, frames, work, spec=fmt.get("particles"))

    cap, cues = fmt.get("captions") or {}, []
    if cap.get("enabled"):
        cues = captions.cues([s for s in segs if s["kind"] == "beat"], cap["words_min"], cap["words_max"])
        captions.srt(cues, work / "captions.srt", cap["case"])
    ch = fmt.get("chapters") or {}
    dips = [(s["start"], s["start"] + s["seconds"]) for s in segs if s["kind"] == "chapter"]
    final = render.mux(silent, voice, work / f"{slug(sb['title'])}.mp4", cues, cap,
                       Path(music) if music else None, fmt.get("transition_seconds", 0.8), work,
                       dips or None, (ch.get("fade_in_s", 0.6), ch.get("fade_out_s", 0.7)), fmt.get("audio"))
    thumb = media.thumbnail(Path(sb["key_art"]), sb["thumbnail_text"], work / "thumbnail.png", fmt["thumbnail"])
    desc = sb.get("description", "")
    if rows := timeline.moments(segs, sb):
        desc = f"{desc}\n\n{cards.key_moments(rows)}".strip()
    (work / "youtube.json").write_text(json.dumps(
        {"title": sb["title"], "description": desc, "tags": sb.get("tags", []),
         "video": str(final), "thumbnail": str(thumb)}, indent=2))
    print(f"[4/4] done: {final}\n      thumbnail: {thumb}\n      upload metadata: {work / 'youtube.json'}")
    return final


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="au", description="AI-directed faceless YouTube videos, animated in OpenToonz.")
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("make", help="direct, animate and render one video")
    m.add_argument("topic")
    m.add_argument("--minutes", type=float, help="override the format's length")
    m.add_argument("--chapters", type=int, help="chapter count N (chapter formats only)")
    m.add_argument("--script", help="use this narration verbatim instead of letting the director write it")
    m.add_argument("--max-images", type=int, help="hard cap on generated images (cost guard)")
    m.add_argument("--plan-only", action="store_true", help="stop after the storyboard + images")
    r = sub.add_parser("render", help="voice + animate + render an existing storyboard folder")
    r.add_argument("work")
    for q in (m, r):
        q.add_argument("--format", default=formats.DEFAULT, help="preset name or path to a format JSON")
        q.add_argument("--backend", choices=["opentoonz", "preview"], default="opentoonz")
        q.add_argument("--tts", choices=["auto", "openai", "say"], default="auto")
        q.add_argument("--music", help="background music file (looped, ducked under the voice)")
        q.add_argument("--out", default="out")
    a = p.parse_args(argv)
    try:
        fmt = formats.load(a.format)
        if a.cmd == "make":
            fmt = formats.size(fmt, a.minutes, a.chapters)
            work = plan(a, fmt)
            if a.plan_only:
                print(f"storyboard ready: {work / 'storyboard.json'}")
                return 0
        else:
            work = Path(a.work)
        produce(work, fmt, a.backend, a.tts, a.music)
    except Exception as e:
        print(f"au: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
