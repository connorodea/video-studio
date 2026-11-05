"""Turn a storyboard into the ordered segments that get voiced, animated and captioned:
an optional intro quote card, a numbered card before each chapter, and the narrated beats."""

from __future__ import annotations

from pathlib import Path

from . import cards


def build(sb: dict, fmt: dict, work: Path) -> list[dict]:
    segs: list[dict] = []
    cdir = work / "cards"
    cdir.mkdir(parents=True, exist_ok=True)
    intro = fmt.get("intro_card") or {}
    if intro.get("enabled") and cards.valid_quote(sb.get("quote")):
        img = cards.quote_card(sb["quote"], intro, cdir / "intro.png")
        segs.append(
            {"kind": "intro", "image": str(img), "motion": "none", "seconds": intro["seconds"], "narration": ""}
        )
    ch = fmt.get("chapters")
    titles = sb.get("chapters") or []
    prev = None
    for b in sb["beats"]:
        n = b.get("chapter")
        if ch and titles and n is not None and n != prev and 1 <= n <= len(titles):
            img = cards.chapter_card(n, titles[n - 1], ch, cdir / f"chapter_{n:02}.png")
            segs.append(
                {
                    "kind": "chapter",
                    "chapter": n,
                    "image": str(img),
                    "motion": "none",
                    "seconds": ch["card_seconds"],
                    "narration": "",
                }
            )
        prev = n
        segs.append(dict(b, kind="beat"))
    return segs


def starts(segs: list[dict]) -> None:
    """Fill each segment's absolute `start` (seconds) from the durations before it."""
    t = 0.0
    for s in segs:
        s["start"] = t
        t += s["seconds"]


def moments(segs: list[dict], sb: dict) -> list[tuple[float, str]]:
    """(start, name) for the YouTube chapter list; empty unless the format has chapters."""
    titles = sb.get("chapters") or []
    if not titles:
        return []
    rows = [(0.0, "INTRO")]
    seen_conclusion = False
    for s in segs:
        if s["kind"] == "chapter":
            rows.append((s["start"], cards.chapter_title(s["chapter"], titles[s["chapter"] - 1])))
        elif s["kind"] == "beat" and s.get("chapter") == len(titles) + 1 and not seen_conclusion:
            seen_conclusion = True
            rows.append((s["start"], "CONCLUSION"))
    return rows
