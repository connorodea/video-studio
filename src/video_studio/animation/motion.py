"""Camera moves, as (scale, dx, dy) per drawing. Shared by both renderers.

dx/dy are pixels at 1920x1080, y down. Each move is eased so it starts and
ends gently, which suits slow, contemplative narration.
"""

from __future__ import annotations

import math

W, H = 1920, 1080
FPS = 24
STEP = 2  # animate "on twos": a new drawing every 2 frames (12 drawings/second)


def ease(t: float) -> float:
    return 0.5 - 0.5 * math.cos(math.pi * t)


MOTIONS = ("zoom_in", "zoom_out", "pan_left", "pan_right", "drift_up", "still", "none")


def pose(motion: str, t: float) -> tuple[float, float, float]:
    e = ease(t)
    pan = 0.06 * W
    return {
        "zoom_in": (1.0 + 0.12 * e, 0.0, 0.0),
        "zoom_out": (1.12 - 0.12 * e, 0.0, 0.0),
        "pan_left": (1.14, pan - 2 * pan * e, 0.0),
        "pan_right": (1.14, -pan + 2 * pan * e, 0.0),
        "drift_up": (1.10 + 0.03 * e, 0.0, 0.04 * H - 0.08 * H * e),
        "still": (1.02 + 0.01 * e, 0.0, 0.0),
        "none": (1.0, 0.0, 0.0),  # camera does not move at all
    }.get(motion, (1.0 + 0.08 * e, 0.0, 0.0))


def frames_per_beat(seconds: list[float]) -> list[int]:
    """Frames per beat, rounded to whole drawings; error carried so audio stays in sync."""
    out, t, done = [], 0.0, 0
    for s in seconds:
        t += s
        n = max(STEP, round(t * FPS / STEP) * STEP - done)
        out.append(n)
        done += n
    return out


def drawings(motion: str, frames: int) -> list[tuple[float, float, float]]:
    k = max(1, frames // STEP)
    return [pose(motion, i / max(1, k - 1)) for i in range(k)]
