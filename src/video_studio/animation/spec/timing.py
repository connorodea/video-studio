"""The edit's timeline from a spec: when each card and beat starts and how long it lasts.

Same rules as `cli.produce` and `timeline.build`: an intro quote card (real quote only), a numbered card
before each chapter, then the beats. A beat lasts its voice plus the sentence pause, or its `seconds`
when that is longer. The voice is measured from `work/audio/vo_NN.wav` when a render already made it;
otherwise it is estimated from the word count at the format's speaking rate, and `measured` says so.
"""

from __future__ import annotations

from pathlib import Path

from .. import cards, media
from .models import Production


def segments(spec: Production, work: Path | None = None) -> list[dict]:
    segs: list[dict] = []
    intro = spec.intro_card
    if intro.enabled and intro.quote:
        segs.append(
            {
                "kind": "intro",
                "name": "Quote card",
                "seconds": float(intro.seconds),
                "image": None,
                "narration": "",
                "voice": None,
                "measured": True,
            }
        )
    plan, titles = spec.format.chapter_plan, [c.title for c in spec.chapters]
    pause, wpm = spec.voice.sentence_pause_s, spec.format.words_per_minute
    prev, nb = None, 0
    for i, b in enumerate(spec.beats, 1):
        if plan and titles and b.chapter is not None and b.chapter != prev and 1 <= b.chapter <= len(titles):
            segs.append(
                {
                    "kind": "chapter",
                    "name": cards.chapter_title(b.chapter, titles[b.chapter - 1]),
                    "chapter": b.chapter,
                    "seconds": float(plan.card_seconds),
                    "image": None,
                    "narration": "",
                    "voice": None,
                    "measured": True,
                }
            )
        prev = b.chapter
        nb += 1
        wav = work / "audio" / f"vo_{nb:02}.wav" if work else None
        measured = bool(wav and wav.exists())
        voiced = media.duration(wav) if measured else len(b.narration.split()) * 60.0 / wpm
        seconds = voiced + pause
        if b.seconds != "auto":
            seconds = max(seconds, float(b.seconds))
        segs.append(
            {
                "kind": "beat",
                "name": b.id or f"beat_{i:03}",
                "chapter": b.chapter,
                "seconds": seconds,
                "image": b.image.path,
                "narration": b.narration,
                "camera": b.camera,
                "layers": b.layers,
                "voice": str(wav) if measured else None,
                "voiced": voiced,
                "measured": measured,
            }
        )
    t = 0.0
    for s in segs:
        s["start"] = t
        t += s["seconds"]
    return segs


def total(segs: list[dict]) -> float:
    return segs[-1]["start"] + segs[-1]["seconds"] if segs else 0.0
