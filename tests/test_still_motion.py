"""Ken Burns on still images (UPS-681): the zoom must glide (no sub-pixel jitter) and no two stills in a row
may make the same camera move.

The smoothness tests render a real 5 s clip from one still through the renderer's own ffmpeg command, then
track two outer vertical lines frame by frame. zoompan truncates its pan offset to whole input pixels, so
the supersample factor decides how big that jitter is: 2x leaves about 0.5 px of wobble and backward steps of
about 0.9 px, 4x leaves about 0.27 px and 0.43 px. The thresholds below sit between those numbers.
"""

import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from video_studio import render
from video_studio.timeline import Asset, AudioClip, Caption, Provenance, Timeline, VisualClip

PROV = Provenance(source="test", license="generated")
W, H, FPS, SECONDS = 540, 960, 30, 5
FRAMES = SECONDS * FPS
# Lines sit at 300, 540 and 780 px on a 1080-wide still. The outer two move outward under zoom_in and inward
# under zoom_out; the middle one stays put, so only the outer two are measured.
LINE_X = (150, 390)  # the same lines at render size
MAX_RESIDUAL_PX = 0.35  # distance from a smooth cubic fit of the line's path
MAX_BACKSTEP_PX = 0.5  # largest one-frame step against the direction of travel


def _still(path: Path) -> None:
    im = Image.new("L", (1080, 1920), 0)
    draw = ImageDraw.Draw(im)
    for x in (300, 540, 780):
        draw.rectangle([x - 2, 0, x + 2, 1919], fill=255)
    for y in range(0, 1920, 80):
        draw.rectangle([0, y, 1079, y + 1], fill=128)
    im.convert("RGB").save(path)


def _render_still(tmp_path: Path, motion: str) -> Path:
    still = tmp_path / "still.png"
    _still(still)
    asset = Asset(id="v", kind="image", path="still.png", sha256="0" * 64, provenance=PROV)
    clip = VisualClip(asset_id="v", start_ms=0, duration_ms=SECONDS * 1000, motion=motion)
    tl = Timeline(width=W, height=H, fps=FPS, duration_ms=SECONDS * 1000, assets=[asset], items=[clip])
    out = tmp_path / f"{motion}.mp4"
    cmd = render._segment_cmd(tl, clip, still, "image", FRAMES, out, "image2")
    subprocess.run(cmd, check=True, cwd=tmp_path, capture_output=True, stdin=subprocess.DEVNULL, timeout=180)
    return out


def _gray_frames(path: Path) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        capture_output=True,
        check=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
    ).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, H, W).astype(float)


def _track(frames: np.ndarray, start: int) -> np.ndarray:
    """Sub-pixel x of one bright line in every frame; the search window follows the line from frame to frame."""
    prof = frames.mean(axis=1)
    centre, xs = start, []
    for row in prof:
        lo, hi = max(0, centre - 30), min(W, centre + 31)
        weight = row[lo:hi] - row[lo:hi].min()
        x = float((weight * np.arange(lo, hi)).sum() / weight.sum())
        xs.append(x)
        centre = int(round(x))
    return np.array(xs)


@pytest.mark.render
@pytest.mark.parametrize("motion", ["zoom_in", "zoom_out"])
def test_still_zoom_glides_without_jitter(tmp_path, motion):
    frames = _gray_frames(_render_still(tmp_path, motion))
    assert frames.shape[0] == FRAMES
    # Outward for zoom_in (left line moves left), inward for zoom_out.
    sign = {"zoom_in": (-1, 1), "zoom_out": (1, -1)}[motion]
    for start, direction in zip(LINE_X, sign, strict=True):
        xs = _track(frames, start)
        steps = np.diff(xs) * direction
        assert steps.sum() > 10, f"{motion}: the line should travel across the frame"
        t = np.arange(len(xs))
        residual = np.abs(xs - np.polyval(np.polyfit(t, xs, 3), t)).max()
        assert residual <= MAX_RESIDUAL_PX, f"{motion}: wobble {residual:.2f}px from a smooth path"
        assert -steps.min() <= MAX_BACKSTEP_PX, f"{motion}: a frame steps back {-steps.min():.2f}px"


def test_still_is_supersampled_before_zoompan(tmp_path):
    """Structural guard: the zoompan input must be at least 4x the output so its pan step is sub-pixel."""
    import re

    still = tmp_path / "still.png"
    _still(still)
    asset = Asset(id="v", kind="image", path="still.png", sha256="0" * 64, provenance=PROV)
    clip = VisualClip(asset_id="v", start_ms=0, duration_ms=1000, motion="zoom_in")
    tl = Timeline(width=1080, height=1920, duration_ms=1000, assets=[asset], items=[clip])
    cmd = render._segment_cmd(tl, clip, still, "image", 30, tmp_path / "o.mp4", "image2")
    vf = cmd[cmd.index("-vf") + 1]
    scaled = re.search(r"scale=(\d+):(\d+)", vf)
    assert scaled, vf
    assert int(scaled.group(1)) >= 4 * 1080, vf
    assert int(scaled.group(2)) >= 4 * 1920, vf


def _vclip(asset_id: str, motion: str, start: int = 0) -> VisualClip:
    return VisualClip(asset_id=asset_id, start_ms=start, duration_ms=1000, motion=motion)


def test_consecutive_stills_never_repeat_a_move():
    from video_studio.timeline import vary_motions

    stills = {"a", "b", "c", "d"}
    items = [
        _vclip("a", "zoom_in", 0),
        _vclip("b", "zoom_in", 1000),
        _vclip("c", "zoom_in", 2000),
        _vclip("d", "zoom_out", 3000),
    ]
    out = vary_motions(items, stills)
    assert [v.motion for v in out] == ["zoom_in", "zoom_out", "zoom_in", "zoom_out"]


def test_variety_respects_time_order_holds_and_video_clips():
    from video_studio.timeline import vary_motions

    # Items arrive out of time order and a caption sits between them; holds and video clips are left alone.
    items = [
        Caption(text="hi", start_ms=0, duration_ms=500),
        _vclip("b", "zoom_in", 1000),
        _vclip("a", "zoom_in", 0),
        _vclip("h", "none", 2000),
        _vclip("h", "none", 3000),
        _vclip("vid", "zoom_in", 4000),
        _vclip("vid", "zoom_in", 5000),
    ]
    out = vary_motions(items, {"a", "b", "h"})
    visuals = sorted((v for v in out if isinstance(v, VisualClip)), key=lambda v: v.start_ms)
    assert [v.motion for v in visuals] == ["zoom_in", "zoom_out", "none", "none", "zoom_in", "zoom_in"]
    assert isinstance(out[0], Caption)
    assert all(isinstance(out[i], VisualClip) for i in range(1, 7))
    # The input is not mutated.
    assert items[1].motion == "zoom_in" and items[2].motion == "zoom_in"


def test_variety_passes_audio_through():
    from video_studio.timeline import vary_motions

    audio = AudioClip(asset_id="n", start_ms=0, duration_ms=1000)
    assert vary_motions([audio], set()) == [audio]
