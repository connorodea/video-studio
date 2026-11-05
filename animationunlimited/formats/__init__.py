import copy
import json
from pathlib import Path

HERE = Path(__file__).parent
DEFAULT = "short_reflection"


def load(name_or_path: str = DEFAULT) -> dict:
    p = Path(name_or_path)
    if not p.exists():
        p = HERE / f"{name_or_path}.json"
    if not p.exists():
        names = ", ".join(sorted(x.stem for x in HERE.glob("*.json")))
        raise RuntimeError(f"unknown format '{name_or_path}'. Available: {names}")
    return json.loads(p.read_text())


def size(fmt: dict, minutes: float | None = None, chapters: int | None = None) -> dict:
    """Return a copy of `fmt` with length, chapter count and word budgets settled.

    `minutes` rescales the whole script; for a chapter format `chapters` (N) sets the chapter
    count and `minutes`, when given, shrinks every part by the same factor.
    """
    f = copy.deepcopy(fmt)
    wpm = f["words_per_minute"]
    ch = f.get("chapters")
    if not ch:
        if minutes:
            f["target_minutes"] = minutes
        f["words"] = round(f["target_minutes"] * wpm)
        return f
    n = chapters or ch["count"]
    if n < 1:
        raise RuntimeError("chapters must be at least 1")
    ref = ch["hook_words"] + n * ch["chapter_words"] + ch["conclusion_words"]
    scale = (minutes * wpm / ref) if minutes else 1.0
    for k in ("hook_words", "chapter_words", "conclusion_words"):
        ch[k] = round(ch[k] * scale)
    ch["count"] = n
    f["words"] = ch["hook_words"] + n * ch["chapter_words"] + ch["conclusion_words"]
    f["target_minutes"] = round(f["words"] / wpm, 2)
    return f


def director_prompt(fmt: dict) -> str:
    """The format's writing brief with its numbers filled in ({i} stays as the chapter placeholder)."""
    text = fmt["director_prompt"]
    ch = fmt.get("chapters")
    if ch:
        for k in ("hook_words", "chapter_words", "conclusion_words"):
            text = text.replace("{" + k + "}", str(ch[k]))
        text = text.replace("N chapters", f"N chapters (N = {ch['count']} for this request)")
    return text
