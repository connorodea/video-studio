"""Voiceover, image fitting, captions, thumbnail."""
from __future__ import annotations

import json
import os
import subprocess
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 1920, 1080


def run(cmd: list[str]) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{Path(cmd[0]).name} failed: {r.stderr.strip()[-800:]}")
    return r.stdout


def duration(path: Path) -> float:
    return float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                      "-of", "default=nw=1:nk=1", str(path)]).strip())


# --- voice -------------------------------------------------------------------
def tts(text: str, out_wav: Path, fmt: dict, engine: str = "auto") -> float:
    """OpenAI TTS when OPENAI_API_KEY is set (natural voice), else macOS `say`."""
    if engine == "auto":
        engine = "openai" if os.environ.get("OPENAI_API_KEY") else "say"
    raw = out_wav.with_suffix(".src")
    if engine == "openai":
        req = urllib.request.Request(
            "https://api.openai.com/v1/audio/speech",
            data=json.dumps({"model": os.environ.get("AU_TTS_MODEL", "gpt-4o-mini-tts"),
                             "voice": fmt.get("tts_voice", "sage"),
                             "instructions": fmt.get("tts_instructions", ""),
                             "input": text, "response_format": "wav"}).encode(),
            headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}",
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=300) as r:
            raw.write_bytes(r.read())
    else:
        raw = raw.with_suffix(".aiff")
        cmd = ["say", "-o", str(raw)]
        if v := os.environ.get("AU_SAY_VOICE"):
            cmd += ["-v", v]
        run(cmd + [text])
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw), "-ar", "48000", "-ac", "2", str(out_wav)])
    raw.unlink()
    return duration(out_wav)


# --- images ------------------------------------------------------------------
def fit(src: Path, out_png: Path) -> Path:
    """Cover-crop any image to exactly 1920x1080."""
    if out_png.exists():
        return out_png
    im = Image.open(src).convert("RGB")
    s = max(W / im.width, H / im.height)
    im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    l, t = (im.width - W) // 2, (im.height - H) // 2
    im.crop((l, t, l + W, t + H)).save(out_png)
    return out_png


def _font(size: int):
    for p in ("/System/Library/Fonts/Supplemental/Didot.ttc",
              "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
              "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf"):
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def thumbnail(key_art: Path, text: str, out: Path, style: dict) -> Path:
    """Big serif words on the left, key art on the right; the CAPS word in the accent colour."""
    tw, th = 1280, 720
    bg = style.get("background", "#ffffff")
    img = Image.new("RGB", (tw, th), bg)
    art = Image.open(key_art).convert("RGB")
    s = th / art.height
    art = art.resize((round(art.width * s), th), Image.LANCZOS)
    img.paste(art, (tw - art.width + art.width // 4, 0))
    d = ImageDraw.Draw(img)
    words = text.split()
    size = 150 if len(words) <= 3 else 110
    f = _font(size)
    y = (th - len(words) * size * 1.05) / 2
    for w in words:
        accent = w.isupper() and len(w) > 1
        fill = style.get("accent_color", "#d4141c") if accent else style.get("text_color", "#111111")
        box = d.textbbox((0, 0), w.upper(), font=f)
        d.rectangle([22, y - 9, 58 + box[2], y + size + 9], fill=bg)
        d.text((40, y), w.upper(), font=f, fill=fill)
        y += size * 1.05
    img.save(out)
    return out


def srt(beats: list[dict], out: Path) -> Path:
    def ts(x: float) -> str:
        ms = round(x * 1000)
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
    t, rows = 0.0, []
    for i, b in enumerate(beats, 1):
        rows.append(f"{i}\n{ts(t)} --> {ts(t + b['seconds'])}\n{b['narration']}\n")
        t += b["seconds"]
    out.write_text("\n".join(rows))
    return out
