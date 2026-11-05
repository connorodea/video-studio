"""Per-layer motion for a layered beat. Pure functions of (layers, camera move, seed), shared by both renderers.

A pose is (scale, dx, dy, breath, rot, glow):
  scale, dx, dy  the layer's share of the camera move (parallax: far layers move less), pixels at 1920x1080, y down
  breath, rot    the figure's own scale and rotation (degrees, counter-clockwise on screen) about its feet
  glow           light-flicker level 0..GLOW_LEVELS-1 on the brightest layer
Every value is a closed form of the drawing index and the seed, so reruns give identical frames.
"""

from __future__ import annotations

import math
import random
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from . import motion as mo
from .env import get as env_get

W, H = mo.W, mo.H
GLOW_LEVELS = 4
GLOW_ALPHA = (0.0, 0.05, 0.10, 0.16)
GLOW_COLOR = (255, 226, 160)
BASE = {"breathe": 0.012, "sway": 0.8, "drift": 11.0}  # figure scale, figure degrees, cloud pixels
CAPS = {"breathe": 0.015, "sway": 1.0, "drift": 14.0}  # never exceeded, whatever the recipe says
# Per-beat motion recipes only scale the amplitudes: p parallax, b breathing, s sway, d cloud drift, f flicker.
RECIPES = {
    "calm": {"p": 1.0, "b": 1.0, "s": 1.0, "d": 1.0, "f": 1.0},
    "breathe": {"p": 0.6, "b": 1.25, "s": 0.8, "d": 0.5, "f": 0.5},
    "drift": {"p": 1.2, "b": 0.4, "s": 0.4, "d": 1.25, "f": 1.0},
    "still_life": {"p": 0.3, "b": 0.0, "s": 0.0, "d": 0.4, "f": 1.0},
}
DEFAULT_RECIPE = "calm"
DEFAULT_ASSETS = "/Volumes/ToshibaODEA/AnimationUnlimited-assets"
GRAIN_FRAMES, GRAIN_ALPHA = 12, 0.35


def brightest(layers: list[dict]) -> int | None:
    return max(range(len(layers)), key=lambda i: (layers[i].get("luma", 0.0), -i)) if layers else None


def plan(layers: list[dict], motion: str, frames: int, seed: str, recipe: str = DEFAULT_RECIPE) -> list[list[tuple]]:
    """[layer][drawing] -> (scale, dx, dy, breath, rot, glow) for a beat of `frames` frames."""
    rc = RECIPES.get(recipe, RECIPES[DEFAULT_RECIPE])
    n = max(1, frames // mo.STEP)
    cam = [mo.pose(motion, i / max(1, n - 1)) for i in range(n)]
    lit = brightest(layers)
    out = []
    for li, ly in enumerate(layers):
        rng = random.Random(f"{seed}:{ly['name']}")
        d = float(ly.get("depth", 0.5))
        pan_w, zoom_w = (0.35 + 0.9 * d) * rc["p"], (0.5 + 0.9 * d) * rc["p"]
        ph = [rng.uniform(0, 2 * math.pi) for _ in range(4)]
        f_breath, f_sway, f_drift = rng.uniform(0.2, 0.3), rng.uniform(0.08, 0.14), rng.uniform(0.025, 0.045)
        f_a, f_b = rng.uniform(0.4, 0.7), rng.uniform(1.1, 1.7)
        a_breath = min(CAPS["breathe"], BASE["breathe"] * rc["b"])
        a_sway = min(CAPS["sway"], BASE["sway"] * rc["s"])
        a_drift = min(CAPS["drift"], BASE["drift"] * rc["d"])
        poses = []
        for k, (s, dx, dy) in enumerate(cam):
            t = k * mo.STEP / mo.FPS
            sc, x, y = 1 + (s - 1) * zoom_w, dx * pan_w, dy * pan_w
            bs, rot, glow = 1.0, 0.0, 0
            if ly["kind"] == "far":
                x += a_drift * math.sin(2 * math.pi * f_drift * t + ph[0])
            if ly["kind"] == "figure":
                bs = 1 + a_breath * math.sin(2 * math.pi * f_breath * t + ph[1])
                rot = a_sway * math.sin(2 * math.pi * f_sway * t + ph[2])
            if li == lit:
                u = 0.5 + 0.5 * (
                    0.6 * math.sin(2 * math.pi * f_a * t + ph[3]) + 0.4 * math.sin(2 * math.pi * f_b * t + ph[0])
                )
                glow = min(GLOW_LEVELS - 1, int(u * GLOW_LEVELS * rc["f"]))
            poses.append([sc, x, y, bs, rot, glow])
        if li == 0:  # the back layer must cover the frame at every drawing: one constant overscan factor
            f = max([1.0] + [max((1 + 2 * abs(p[1]) / W) / p[0], (1 + 2 * abs(p[2]) / H) / p[0]) for p in poses])
            for p in poses:
                p[0] *= f * 1.0002  # a hair extra: rounding must never expose the edge
        out.append(
            [(round(p[0], 5), round(p[1], 2), round(p[2], 2), round(p[3], 5), round(p[4], 4), p[5]) for p in poses]
        )
    return out


# --- geometry, shared by the Pillow renderer and the tests --------------------------
def forward(pose: tuple, anchor) -> np.ndarray:
    """3x3 matrix taking source points to output points, both in pixels centred on the frame, y down.
    Breathing and sway pivot on the anchor (the figure's feet); the camera share (scale, dx, dy) then acts on the frame centre."""
    sc, dx, dy, bs, rot, _ = pose
    th = math.radians(rot)
    c, s = math.cos(th), math.sin(th)
    local = np.array([[bs * c, bs * s, 0.0], [-bs * s, bs * c, 0.0], [0.0, 0.0, 1.0]])
    if anchor is not None:
        a = np.array([anchor[0] - W / 2, anchor[1] - H / 2])
        shift = np.array([[1.0, 0.0, a[0]], [0.0, 1.0, a[1]], [0.0, 0.0, 1.0]])
        unshift = np.array([[1.0, 0.0, -a[0]], [0.0, 1.0, -a[1]], [0.0, 0.0, 1.0]])
        local = shift @ local @ unshift
    cam = np.array([[sc, 0.0, dx], [0.0, sc, dy], [0.0, 0.0, 1.0]])
    return cam @ local


def draw_layer(im: Image.Image, pose: tuple, anchor) -> Image.Image:
    """The layer (RGBA, frame-sized) drawn at `pose`, with Pillow."""
    inv = np.linalg.inv(forward(pose, anchor))
    to_px = np.array([[1.0, 0.0, W / 2], [0.0, 1.0, H / 2], [0.0, 0.0, 1.0]])
    to_ctr = np.array([[1.0, 0.0, -W / 2], [0.0, 1.0, -H / 2], [0.0, 0.0, 1.0]])
    m = to_px @ inv @ to_ctr
    return im.transform((W, H), Image.AFFINE, tuple(m[:2].ravel()), resample=Image.BICUBIC)


# --- light flicker ----------------------------------------------------------------
def glow_sprites(layer: dict, folder: Path) -> list[Path | None]:
    """One RGBA overlay per glow level: warm light on the layer's bright pixels only, so the flicker stays inside the layer."""
    folder.mkdir(parents=True, exist_ok=True)
    px = np.asarray(Image.open(layer["file"]).convert("RGBA"), np.float32)
    y = (px[..., :3] @ np.array([0.299, 0.587, 0.114], np.float32)) / 255
    weight = np.clip((y - 0.45) / 0.4, 0, 1) * px[..., 3] / 255
    out: list[Path | None] = [None]
    for lv in range(1, GLOW_LEVELS):
        p = folder / f"glow_{layer['name']}_{lv}.png"
        if not p.exists():
            a = (weight * GLOW_ALPHA[lv] * 255).astype(np.uint8)
            Image.fromarray(np.dstack([np.broadcast_to(np.array(GLOW_COLOR, np.uint8), (H, W, 3)), a]), "RGBA").save(p)
        out.append(p)
    return out


# --- film grain from the Drive assets ------------------------------------------------
def grain_source() -> Path | None:
    root = Path(env_get("AU_ASSETS", DEFAULT_ASSETS))
    if not root.exists():
        return None
    found = sorted(
        p
        for pat in ("raw/*/OVERLAYS/*.mp4", "raw/*/*/OVERLAYS/*.mp4")
        for p in root.glob(pat)
        if "grain" in p.name.lower()
    )
    return found[0] if found else None


def grain_frames(folder: Path, n: int = GRAIN_FRAMES) -> list[Path]:
    """n RGBA frames of real 16 mm film grain. Alpha follows the grain's brightness, so pasting it with the normal
    'over' operation lightens the picture where the grain is bright, as a screen blend of grain over dark footage does.
    [] when the asset is not there (nothing is faked)."""
    have = [folder / f"grain_{i:02}.png" for i in range(n)]
    if all(p.exists() for p in have):
        return have
    src = grain_source()
    if src is None:
        return []
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(src),
                "-vf",
                f"scale={W}:{H},fps={mo.FPS}",
                "-frames:v",
                str(n),
                str(Path(tmp) / "g_%02d.png"),
            ],
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            return []
        for i, p in enumerate(have):
            rgb = np.asarray(Image.open(Path(tmp) / f"g_{i + 1:02}.png").convert("RGB"))
            y = (rgb.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)) / 255
            a = (np.clip((y - 0.3) / 0.7, 0, 1) * GRAIN_ALPHA * 255).astype(np.uint8)
            Image.fromarray(np.dstack([rgb, a]), "RGBA").save(p)
    return have


def grain_index(drawing: int, n: int) -> int:
    return (drawing * 5) % n  # 5 is coprime to 12: every grain frame is used before one repeats
