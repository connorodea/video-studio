"""Phrase captions: split narration into short phrases, time them by word share, draw them.

ffmpeg on the dev machine has no libass, so captions are drawn with Pillow into a PNG
sequence (transparent frames between phrases) that mux() overlays onto the video.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1920, 1080
FPS = 24
_SENTENCE = re.compile(r'[^.!?…]+(?:[.!?…]+["”’\']*)|[^.!?…]+$')
_CLAUSE_END = (",", ";", ":", "—", "–")


def _even_split(words: list[str], hi: int) -> list[list[str]]:
    k = math.ceil(len(words) / hi)
    base, extra = divmod(len(words), k)
    out, i = [], 0
    for j in range(k):
        n = base + (1 if j < extra else 0)
        out.append(words[i:i + n])
        i += n
    return out


def _sentence_phrases(words: list[str], lo: int, hi: int) -> list[list[str]]:
    if len(words) <= hi:
        return [words]
    clauses, cur = [], []
    for w in words:
        cur.append(w)
        if w.endswith(_CLAUSE_END):
            clauses.append(cur)
            cur = []
    if cur:
        clauses.append(cur)
    pieces = [p for c in clauses for p in (_even_split(c, hi) if len(c) > hi else [c])]
    out, cur = [], []
    for p in pieces:  # merge only while the running phrase is still too short
        if cur and (len(cur) >= lo or len(cur) + len(p) > hi):
            out.append(cur)
            cur = []
        cur += p
    if cur:
        if out and len(cur) < lo and len(out[-1]) + len(cur) <= hi:
            out[-1] += cur
        else:
            out.append(cur)
    return out


def phrases(text: str, lo: int = 3, hi: int = 9) -> list[str]:
    """Split text into phrases of lo..hi words, preferring sentence and clause boundaries.
    A sentence shorter than lo words stays whole."""
    out: list[str] = []
    for s in _SENTENCE.findall(" ".join(text.split())):
        words = s.split()
        if words:
            out += [" ".join(p) for p in _sentence_phrases(words, lo, hi)]
    return out


def cues(segments: list[dict], lo: int, hi: int) -> list[tuple[float, float, str]]:
    """(start, end, text) for every phrase. Each segment: {"start", "voiced", "narration"} in
    seconds; the voiced time of a segment is shared among its phrases by word count."""
    rows = []
    for seg in segments:
        ps = phrases(seg.get("narration", ""), lo, hi)
        total = sum(len(p.split()) for p in ps)
        t = seg["start"]
        for p in ps:
            d = seg["voiced"] * len(p.split()) / total
            rows.append((t, t + d, p))
            t += d
    return rows


def _fmt(case: str, text: str) -> str:
    return text.upper() if case == "upper" else text


def srt(rows: list[tuple[float, float, str]], out: Path, case: str = "sentence") -> Path:
    def ts(x: float) -> str:
        ms = round(x * 1000)
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
    out.write_text("\n".join(f"{i}\n{ts(a)} --> {ts(b)}\n{_fmt(case, t)}\n"
                             for i, (a, b, t) in enumerate(rows, 1)))
    return out


# --- drawing -------------------------------------------------------------------
_SANS = ["/System/Library/Fonts/HelveticaNeue.ttc", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
         "/System/Library/Fonts/Supplemental/Verdana Bold.ttf",
         "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]  # Linux (the render image)
_SERIF = ["/System/Library/Fonts/Supplemental/Didot.ttc", "/System/Library/Fonts/Supplemental/Georgia.ttf",
          "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
          "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf"]
_SERIF_ITALIC = ["/System/Library/Fonts/Supplemental/Georgia Italic.ttf",
                 "/System/Library/Fonts/Supplemental/Times New Roman Italic.ttf",
                 "/usr/share/fonts/truetype/liberation/LiberationSerif-Italic.ttf"]


def font(kind: str, size: int, bold: bool = False, italic: bool = False) -> ImageFont.FreeTypeFont:
    """Best installed font for 'sans' or 'serif'; falls back to Pillow's default."""
    paths = _SANS if kind == "sans" else (_SERIF_ITALIC + _SERIF if italic else _SERIF)
    for p in paths:
        if not Path(p).exists():
            continue
        if p.endswith(".ttc") and kind == "sans":  # pick the semibold/bold face inside the collection
            for i in range(20):
                try:
                    f = ImageFont.truetype(p, size, index=i)
                except OSError:
                    break
                if bold and any(k in f.getname()[1] for k in ("Bold", "Medium")) and "Italic" not in f.getname()[1]:
                    return f
            return ImageFont.truetype(p, size, index=0)
        return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def wrap(d: ImageDraw.ImageDraw, text: str, f, max_w: int) -> list[str]:
    lines, cur = [], ""
    for w in text.split():
        t = f"{cur} {w}".strip()
        if cur and d.textlength(t, font=f) > max_w:
            lines.append(cur)
            cur = w
        else:
            cur = t
    return lines + ([cur] if cur else [])


def caption_image(text: str, style: dict, alpha: float = 1.0) -> Image.Image:
    """Full-frame RGBA with the phrase centred at style['y_pct'] and a soft drop shadow."""
    size = round(H * style["size_pct"] / 100)
    f = font(style["font"], size, style.get("bold", False))
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    lines = wrap(d, _fmt(style["case"], text), f, round(W * 0.62))
    lh = round(size * 1.2)
    y0 = round(H * style["y_pct"] / 100 - lh * len(lines) / 2)
    color = style.get("color", "#FFFFFF")
    if style.get("shadow", True):
        sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        sd = ImageDraw.Draw(sh)
        for i, line in enumerate(lines):
            x = (W - sd.textlength(line, font=f)) / 2
            sd.text((x + 2, y0 + i * lh + 3), line, font=f, fill=(0, 0, 0, 200))
        layer = Image.alpha_composite(sh.filter(ImageFilter.GaussianBlur(3)), layer)
        d = ImageDraw.Draw(layer)
    for i, line in enumerate(lines):
        x = (W - d.textlength(line, font=f)) / 2
        d.text((x, y0 + i * lh), line, font=f, fill=color)
    if alpha < 1:
        layer.putalpha(layer.getchannel("A").point(lambda v: round(v * alpha)))
    return layer


def overlay_list(rows: list[tuple[float, float, str]], total: float, style: dict, work: Path) -> Path:
    """Write a concat-demuxer list of caption PNGs (blank between phrases) covering `total` s."""
    d = work / "captions"
    d.mkdir(parents=True, exist_ok=True)
    blank = d / "blank.png"
    Image.new("RGBA", (W, H), (0, 0, 0, 0)).save(blank, compress_level=1)
    steps = 2 if style.get("fade_s", 0) > 0 else 0
    entries: list[tuple[Path, float]] = []
    t = 0.0

    def hold(path: Path, until: float):
        nonlocal t
        if until - t > 1e-4:
            entries.append((path, until - t))
            t = until

    for i, (a, b, text) in enumerate(rows):
        hold(blank, a)
        f = min(style.get("fade_s", 0) / max(steps, 1), (b - a) / (2 * steps + 2)) if steps else 0
        ramps = []
        for k in range(steps):  # partly transparent copies stand in for a fade
            p = d / f"c{i:04}_a{k}.png"
            caption_image(text, style, (k + 1) / (steps + 1)).save(p, compress_level=1)
            ramps.append(p)
        full = d / f"c{i:04}.png"
        caption_image(text, style).save(full, compress_level=1)
        for k, p in enumerate(ramps):
            hold(p, a + f * (k + 1))
        hold(full, b - f * steps)
        for k in reversed(range(steps)):
            hold(ramps[k], b - f * k)
    hold(blank, max(total, t))
    lst = d / "list.txt"
    body = "".join(f"file '{p.resolve()}'\nduration {s:.4f}\n" for p, s in entries)
    lst.write_text(body + f"file '{entries[-1][0].resolve()}'\n")  # concat demuxer drops the last duration
    return lst
