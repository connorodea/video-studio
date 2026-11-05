"""Make a 2-beat job folder whose pictures look like scenes (sky, mountains, forest, ground, a lone figure), so the
local matte and depth models have something to cut. Textured everywhere, so per-layer motion can be measured.
No paid API is touched.   python3 make_layered_job.py /tmp/au-layered-job"""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

W, H = 1920, 1080


def noise(rng, scale, amp):
    small = rng.random((H // scale + 2, W // scale + 2)).astype(np.float32)
    im = Image.fromarray((small * 255).astype(np.uint8)).resize((W + scale * 2, H + scale * 2), Image.BICUBIC)
    return (np.asarray(im, np.float32)[:H, :W] / 255 - 0.5) * 2 * amp


def ridge(rng, y0, amp, scale):
    x = np.arange(W)
    n = np.interp(x, np.linspace(0, W, W // scale + 2), rng.random(W // scale + 2))
    return (y0 - amp * n).astype(int)


def textured(base, rng, amp=14):
    h, w = base.shape[:2]
    n = (noise(rng, 6, amp) + noise(rng, 24, amp * 0.8))[:h, :w]
    a = np.dstack([base[..., c] + n for c in range(3)])
    return np.clip(a, 0, 255).astype(np.uint8)


def figure(im, cx, feet, h, cloak):
    d = ImageDraw.Draw(im)
    top = feet - h
    d.ellipse([cx - 34, top, cx + 34, top + 70], fill=(232, 196, 160))  # head
    d.polygon([(cx - 40, top + 62), (cx + 40, top + 62), (cx + 120, feet), (cx - 120, feet)], fill=cloak)  # cloak
    d.polygon(
        [(cx - 40, top + 62), (cx - 52, top + 120), (cx - 120, feet)], fill=tuple(min(255, c + 60) for c in cloak)
    )  # rim light
    a = np.asarray(im).astype(np.int16)
    cloth = (np.abs(a - np.array(cloak)).sum(-1) < 40) | (
        np.abs(a - np.array([min(255, c + 60) for c in cloak])).sum(-1) < 40
    )
    a[cloth] += ((np.random.default_rng(feet).random(cloth.sum()) - 0.5) * 70).astype(np.int16)[
        :, None
    ]  # fabric texture
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def scene_a(rng):
    """Dusk landscape: sky, far mountains, forest, grass, figure."""
    y = np.linspace(0, 1, H, dtype=np.float32)[:, None, None]
    sky = (np.array([20, 30, 80]) * (1 - y) + np.array([250, 150, 90]) * y) * np.ones((H, W, 3), np.float32)
    a = np.clip(sky + noise(rng, 90, 25)[..., None], 0, 255)
    a = textured(a, rng, 6)
    im = Image.fromarray(a)
    d = ImageDraw.Draw(im)
    for yy, col in ((ridge(rng, 560, 130, 120), (58, 62, 112)), (ridge(rng, 650, 90, 80), (30, 52, 66))):
        d.polygon([(0, H)] + [(x, int(v)) for x, v in enumerate(yy)] + [(W, H)], fill=col)
    arr = np.asarray(im).copy()
    arr[540:760] = textured(arr[540:760].astype(np.float32), rng, 18)
    ground = np.zeros((H, W, 3), np.float32) + np.array([46, 38, 28])
    ground[:] = textured(ground, rng, 20)
    arr[760:] = ground[760:]
    im = Image.fromarray(arr)
    ImageDraw.Draw(im).polygon(
        [(0, 1080), (0, 930)] + [(x, 930 + int(40 * np.sin(x / 90))) for x in range(0, W, 30)] + [(W, 930), (W, 1080)],
        fill=(30, 26, 20),
    )
    return figure(im, 900, 905, 380, (170, 40, 50))


def scene_b(rng):
    """Moonlit room: wall, big window, floor, foreground table edge, figure."""
    a = np.zeros((H, W, 3), np.float32) + np.array([30, 36, 62])
    a = textured(a, rng, 10)
    im = Image.fromarray(a)
    d = ImageDraw.Draw(im)
    d.rectangle([1100, 160, 1700, 700], fill=(150, 175, 230))
    d.ellipse([1300, 230, 1460, 390], fill=(250, 248, 225))
    for x in range(1100, 1700, 150):
        d.line([(x, 160), (x, 700)], fill=(28, 30, 50), width=10)
    arr = np.asarray(im).copy()
    arr[160:700, 1100:1700] = textured(arr[160:700, 1100:1700].astype(np.float32), rng, 12)
    floor = np.zeros((H - 700, W, 3), np.float32) + np.array([66, 48, 40])
    arr[700:] = textured(floor, rng, 16)
    im = Image.fromarray(arr)
    ImageDraw.Draw(im).rectangle([0, 900, W, H], fill=(24, 18, 16))
    tex = Image.fromarray(textured(np.zeros((H - 900, W, 3), np.float32) + np.array([24, 18, 16]), rng, 14))
    im.paste(tex, (0, 900))
    return figure(im, 620, 880, 400, (60, 90, 190))


job = Path(sys.argv[1])
(job / "images").mkdir(parents=True, exist_ok=True)
(job / "audio").mkdir(exist_ok=True)
rng = np.random.default_rng(11)
for i, make in enumerate((scene_a, scene_b), 1):
    make(rng).save(job / "images" / f"beat_{i:02}.png")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=f={200 + i * 80}:d={(7.4, 4.4)[i - 1]}",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(job / "audio" / f"vo_{i:02}.wav"),
        ],
        check=True,
    )
art = str(job / "images" / "beat_01.png")
json.dump(
    {
        "title": "Layered Animation Proof",
        "thumbnail_text": "LAYERS",
        "description": "proof",
        "tags": ["proof"],
        "key_art": art,
        "beats": [
            {"narration": "A figure stands in the dusk.", "image": art, "motion": "pan_right", "recipe": "drift"},
            {
                "narration": "A figure watches the moon from a room.",
                "image": str(job / "images" / "beat_02.png"),
                "motion": "zoom_in",
                "recipe": "breathe",
            },
        ],
    },
    open(job / "storyboard.json", "w"),
    indent=2,
)
print(f"layered test job ready: {job}")
