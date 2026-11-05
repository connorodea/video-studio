"""Full-frame title cards: the intro quote card and the numbered chapter cards."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from .captions import H, W, font, wrap

_NO_AUTHOR = {
    "",
    "unknown",
    "anonymous",
    "unattributed",
    "n/a",
    "na",
    "none",
    "various",
    "uncredited",
    "traditional",
    "proverb",
    "ancient proverb",
    "old proverb",
    "attributed",
    "me",
    "ai",
}
MAX_QUOTE_WORDS = 25


def valid_quote(q: dict | None) -> bool:
    """A quote card needs words and a named source. The director must supply a real quote;
    anything unattributed, empty or longer than 25 words is dropped, so the card is skipped."""
    if not isinstance(q, dict):
        return False
    text, author = str(q.get("text", "")).strip(), str(q.get("author", "")).strip()
    if not text or author.lower().strip(".") in _NO_AUTHOR or len(author) < 3:
        return False
    return len(text.split()) <= MAX_QUOTE_WORDS


def _centered(d: ImageDraw.ImageDraw, lines: list[str], f, y: float, lh: int, fill) -> float:
    for line in lines:
        d.text(((W - d.textlength(line, font=f)) / 2, y), line, font=f, fill=fill)
        y += lh
    return y


def quote_card(q: dict, style: dict, out: Path) -> Path:
    """Black card: the quote in serif (italic when the format asks), the author below in grey."""
    img = Image.new("RGB", (W, H), style.get("background", "#000000"))
    d = ImageDraw.Draw(img)
    qf = font("serif", round(H * 0.058), italic=style.get("italic", False))
    af = font("serif", round(H * 0.034), italic=style.get("italic", False))
    text = "“" + str(q["text"]).strip().strip('"“”') + "”"
    q_lines = wrap(d, text, qf, round(W * 0.6))
    attribution = "— " + str(q["author"]).strip()
    if q.get("source"):
        attribution += f", {str(q['source']).strip()}"
    a_lines = wrap(d, attribution, af, round(W * 0.6))
    qlh, alh = round(H * 0.058 * 1.3), round(H * 0.034 * 1.4)
    total = qlh * len(q_lines) + H * 0.04 + alh * len(a_lines)
    y = (H - total) / 2
    y = _centered(d, q_lines, qf, y, qlh, style.get("color", "#FFFFFF"))
    _centered(d, a_lines, af, y + H * 0.04, alh, style.get("attribution_color", "#9a9a9a"))
    img.save(out)
    return out


def chapter_title(n: int, title: str) -> str:
    return f"{n}. {title.strip()}".upper()


def chapter_card(n: int, title: str, style: dict, out: Path) -> Path:
    """Black card, white all-caps serif, "N. TITLE", wrapped to at most three lines."""
    img = Image.new("RGB", (W, H), style.get("background", "#000000"))
    d = ImageDraw.Draw(img)
    size = round(H * 0.065)
    text = chapter_title(n, title)
    while True:
        f = font("serif", size)
        lines = wrap(d, text, f, round(W * 0.56))
        if len(lines) <= 3 or size < 28:
            break
        size = round(size * 0.9)
    lh = round(size * 1.3)
    _centered(d, lines, f, (H - lh * len(lines)) / 2, lh, style.get("color", "#FFFFFF"))
    img.save(out)
    return out


def stamp(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60:02}:{s % 60:02}"


def key_moments(rows: list[tuple[float, str]]) -> str:
    """YouTube chapter list. The first entry must start at 00:00 for YouTube to read it."""
    return "KEY MOMENTS\n" + "\n".join(f"{stamp(t)} {name}" for t, name in rows)
