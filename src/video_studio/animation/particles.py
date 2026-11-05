"""Particle overlay (dust / stars / fireflies), identical in both render backends.

Every particle's position and brightness is a closed-form function of time, so the Pillow
preview and the OpenToonz script (which pastes the same small sprites with ImageBuilder) agree
frame for frame, and the script only carries 11 numbers per particle instead of every position.
"""

from __future__ import annotations

import math
import random
from pathlib import Path

from PIL import Image

from . import motion as mo

LEVELS = (0.25, 0.5, 0.75, 1.0)  # sprite brightness steps; twinkling picks one per drawing
SIZES = {"dust": (3, 5, 7), "stars": (11, 17, 23), "fireflies": (9, 15, 23)}
KINDS = tuple(SIZES)

# One particle: x0 y0 vx vy amp freq phase size base rate phase2
FIELDS = ("x0", "y0", "vx", "vy", "amp", "freq", "phase", "size", "base", "rate", "phase2")

# per-kind motion: (speed range px/s, wobble amp px, wobble Hz, twinkle Hz, base brightness range)
_FEEL = {
    "dust": ((3, 12), (2, 8), (0.05, 0.15), (0.05, 0.2), (0.45, 0.8)),
    "stars": ((0, 0.01), (0, 0.01), (0.05, 0.1), (0.25, 0.7), (0.6, 1.0)),
    "fireflies": ((4, 14), (25, 70), (0.08, 0.25), (0.15, 0.45), (0.6, 1.0)),
}


def field(spec: dict | None, seed: str) -> list[list[float]]:
    """The particles of one image: a list of FIELDS-length number lists. Empty when the
    format has none, or when this image falls outside the format's `coverage`."""
    if not spec or spec.get("kind") not in KINDS:
        return []
    rng = random.Random(f"{spec['kind']}:{seed}")
    if rng.random() >= spec.get("coverage", 1.0):
        return []
    speed, amp, freq, rate, base = _FEEL[spec["kind"]]
    out = []
    for _ in range(int(spec.get("density", 8))):
        ang = rng.uniform(0, 2 * math.pi) if spec["kind"] == "fireflies" else rng.uniform(-2.2, -1.0)
        v = rng.uniform(*speed)
        out.append(
            [
                rng.uniform(0, mo.W),
                rng.uniform(0, mo.H),
                v * math.cos(ang),
                v * math.sin(ang),
                rng.uniform(*amp),
                rng.uniform(*freq),
                rng.uniform(0, 2 * math.pi),
                rng.randrange(len(SIZES[spec["kind"]])),
                rng.uniform(*base),
                rng.uniform(*rate),
                rng.uniform(0, 2 * math.pi),
            ]
        )
    return out


def at(p: list[float], t: float, n_levels: int = len(LEVELS)) -> tuple[int, float, float, int]:
    """(size index, x, y, brightness level) of particle p at t seconds into its image."""
    x0, y0, vx, vy, amp, freq, ph, size, base, rate, ph2 = p
    x = (x0 + vx * t + amp * math.sin(2 * math.pi * freq * t + ph)) % mo.W
    y = (y0 + vy * t + amp * math.cos(2 * math.pi * freq * 0.7 * t + ph)) % mo.H
    a = max(0.0, min(1.0, base * (0.55 + 0.45 * math.sin(2 * math.pi * rate * t + ph2))))
    return int(size), x, y, min(n_levels - 1, int(a * n_levels))


def frame(ps: list[list[float]], drawing: int) -> list[tuple[int, float, float, int]]:
    return [at(p, drawing * mo.STEP / mo.FPS) for p in ps]


# --- sprites ---------------------------------------------------------------------
def _rgb(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def sprite(kind: str, size_idx: int, level: int, color: str) -> Image.Image:
    """A small soft RGBA sprite for one size and brightness level."""
    d = SIZES[kind][size_idx]
    r, g, b = _rgb(color)
    c, px = (d - 1) / 2, []
    for yy in range(d):
        for xx in range(d):
            dx, dy = (xx - c) / (d / 2), (yy - c) / (d / 2)
            rad = math.hypot(dx, dy)
            if kind == "stars":  # four-point glint: two thin beams through a bright core
                v = max(
                    math.exp(-((dx / 0.12) ** 2)) * max(0.0, 1 - abs(dy)) ** 2,
                    math.exp(-((dy / 0.12) ** 2)) * max(0.0, 1 - abs(dx)) ** 2,
                    math.exp(-((rad / 0.35) ** 2)),
                )
            elif kind == "fireflies":  # bright core inside a soft halo
                v = min(1.0, math.exp(-((rad / 0.28) ** 2)) * 1.2 + 0.35 * math.exp(-((rad / 0.75) ** 2)))
            else:  # dust: a soft speck
                v = math.exp(-((rad / 0.55) ** 2))
            px.append((r, g, b, round(255 * min(1.0, v) * LEVELS[level])))
    im = Image.new("RGBA", (d, d))
    im.putdata(px)
    return im


def sprite_sheet(spec: dict) -> dict[tuple[int, int], Image.Image]:
    return {
        (s, lv): sprite(spec["kind"], s, lv, spec.get("color", "#FFFFFF"))
        for s in range(len(SIZES[spec["kind"]]))
        for lv in range(len(LEVELS))
    }


def draw(im: Image.Image, parts, sheet: dict) -> Image.Image:
    """Paste one drawing's particles (from frame()) onto an RGB frame, in place."""
    for s, x, y, lv in parts:
        sp = sheet[(s, lv)]
        im.paste(sp.convert("RGB"), (round(x - sp.width / 2), round(y - sp.height / 2)), sp.getchannel("A"))
    return im


def write_sprites(spec: dict, folder: Path) -> dict[str, str]:
    """Save every sprite as PNG for OpenToonz; returns {"size,level": path}."""
    folder.mkdir(parents=True, exist_ok=True)
    out = {}
    for (s, lv), im in sprite_sheet(spec).items():
        p = folder / f"sprite_{s}_{lv}.png"
        im.save(p)
        out[f"{s},{lv}"] = str(p)
    return out


# The same closed form as at(), for the OpenToonz script.
JS = """function partAt(p, t) {
  var TWO_PI = 2 * Math.PI;
  var x = (p[0] + p[2] * t + p[4] * Math.sin(TWO_PI * p[5] * t + p[6])) % W; if (x < 0) x += W;
  var y = (p[1] + p[3] * t + p[4] * Math.cos(TWO_PI * p[5] * 0.7 * t + p[6])) % H; if (y < 0) y += H;
  var a = Math.max(0, Math.min(1, p[8] * (0.55 + 0.45 * Math.sin(TWO_PI * p[9] * t + p[10]))));
  return [Math.floor(p[7]), x, y, Math.min(@MAX@, Math.floor(a * @N@))];
}""".replace("@MAX@", str(len(LEVELS) - 1)).replace("@N@", str(len(LEVELS)))
