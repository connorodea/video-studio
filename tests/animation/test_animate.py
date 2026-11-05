import math

import numpy as np
import pytest
from PIL import Image

from video_studio.animation import animate
from video_studio.animation import motion as mo

W, H = mo.W, mo.H


def stack(figure=True):
    ls = [
        {"name": "0_far", "kind": "far", "order": 0, "depth": 0.1, "luma": 0.55},
        {"name": "1_mid", "kind": "mid", "order": 1, "depth": 0.4, "luma": 0.3},
    ]
    if figure:
        ls.append(
            {"name": "2_figure", "kind": "figure", "order": 2, "depth": 0.55, "luma": 0.2, "anchor": [960.0, 900.0]}
        )
    ls.append({"name": f"{len(ls)}_near", "kind": "near", "order": len(ls), "depth": 0.9, "luma": 0.1})
    return ls


def plan(motion="pan_right", frames=96, seed="job:1", recipe="calm", ls=None):
    return animate.plan(ls or stack(), motion, frames, seed, recipe)


def col(p, i):
    return np.array([[q[i] for q in layer] for layer in p])


def test_one_pose_per_drawing_per_layer():
    p = plan(frames=96)
    assert len(p) == 4 and all(len(x) == len(mo.drawings("pan_right", 96)) for x in p)
    assert all(len(q) == 6 for q in p[0])


def test_deterministic_and_seeded():
    assert plan() == plan()
    assert plan(seed="job:2") != plan(seed="job:1")


def test_far_layers_move_less_than_near_layers():
    p = plan("pan_right")
    travel = [np.ptp(col(p, 1)[i]) for i in range(4)]
    assert travel[0] < travel[1] < travel[3]  # far < mid < near


def test_zoom_is_weighted_by_depth():
    p = plan("zoom_in")
    end = col(p, 0)[:, -1]
    assert end[0] < end[1] < end[3]


def test_camera_track_is_the_directors_move():
    p = plan("pan_left")
    near_dx = col(p, 1)[3]
    assert near_dx[0] > 0 > near_dx[-1]  # pan_left starts right of centre and ends left of it
    assert plan("none")[3][0][1] == pytest.approx(plan("none")[3][-1][1], abs=1.0)  # no camera move


def test_figure_breathes_at_most_one_and_a_half_percent_and_sways_one_degree():
    p = plan("none", frames=480)
    fig = 2
    bs, rot = col(p, 3)[fig], col(p, 4)[fig]
    assert np.ptp(bs) > 0.004 and np.max(np.abs(bs - 1)) <= 0.015 + 1e-9
    assert np.ptp(rot) > 0.3 and np.max(np.abs(rot)) <= 1.0 + 1e-9


def test_only_the_figure_has_breath_and_sway():
    p = plan("none", frames=240)
    for i in (0, 1, 3):
        assert np.all(col(p, 3)[i] == 1.0) and np.all(col(p, 4)[i] == 0.0)


def test_clouds_drift_at_most_fourteen_pixels_even_with_no_camera_move():
    p = plan("none", frames=960)
    far_dx = col(p, 1)[0]
    assert np.ptp(far_dx) > 3 and np.max(np.abs(far_dx)) <= 14 + 1e-9
    assert np.all(col(p, 1)[1] == 0)  # mid layer: no secondary drift


def test_far_layer_always_covers_the_frame():
    for motion in mo.MOTIONS:
        p = plan(motion, frames=96)
        sc, dx, dy = col(p, 0)[0], col(p, 1)[0], col(p, 2)[0]
        assert np.all((sc - 1) * W / 2 >= np.abs(dx) - 1e-6), motion
        assert np.all((sc - 1) * H / 2 >= np.abs(dy) - 1e-6), motion


def test_light_flicker_only_on_the_brightest_layer():
    ls = stack()
    assert animate.brightest(ls) == 0
    p = plan(frames=480, ls=ls)
    g = col(p, 5)
    assert set(np.unique(g[0])) <= set(range(animate.GLOW_LEVELS)) and len(np.unique(g[0])) > 1
    assert np.all(g[1:] == 0)


def test_recipes_scale_amplitudes_and_never_exceed_the_caps():
    base = col(plan("none", 480, recipe="calm"), 3)[2]
    still = col(plan("none", 480, recipe="still_life"), 3)[2]
    assert np.all(still == 1.0) and np.ptp(base) > 0
    for name in animate.RECIPES:
        p = plan("none", 480, recipe=name)
        assert np.max(np.abs(col(p, 3)[2] - 1)) <= 0.015 + 1e-9
        assert np.max(np.abs(col(p, 4)[2])) <= 1.0 + 1e-9
        assert np.max(np.abs(col(p, 1)[0])) <= 14 + 1e-9


def test_unknown_recipe_is_calm():
    assert plan(recipe="nope") == plan(recipe="calm")


def test_no_figure_means_no_breath():
    p = plan("none", 240, ls=stack(figure=False))
    assert np.all(col(p, 3) == 1.0)


def test_affine_identity_and_feet_stay_put_under_sway():
    ident = (1.0, 0.0, 0.0, 1.0, 0.0, 0)
    assert np.allclose(animate.forward(ident, None), np.eye(3))
    feet = (960.0, 900.0)
    m = animate.forward((1.0, 0.0, 0.0, 1.012, 1.0, 0), feet)
    c = np.array([feet[0] - W / 2, feet[1] - H / 2, 1.0])
    assert np.allclose(m @ c, c, atol=1e-6)  # breathing and sway pivot on the feet
    head = np.array([960 - W / 2, 300 - H / 2, 1.0])
    assert abs((m @ head)[0] - head[0]) > 1.0  # but the head moves


def test_positive_rotation_is_counter_clockwise_on_screen():
    m = animate.forward((1.0, 0.0, 0.0, 1.0, 10.0, 0), (W / 2, H / 2))
    right = m @ np.array([100.0, 0.0, 1.0])
    assert right[1] < 0  # a point to the right of the pivot rises (y is down)


def test_draw_layer_matches_the_forward_matrix():
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    im.paste((255, 0, 0, 255), (900, 500, 1020, 620))
    out = animate.draw_layer(im, (1.0, 100.0, 40.0, 1.0, 0.0, 0), None)
    a = np.asarray(out)
    assert a[560 + 40, 960 + 100, 0] == 255 and a[560, 960 - 100 + 20, 3] == 0


def test_grain_frames_are_empty_without_the_asset(tmp_path, monkeypatch):
    monkeypatch.setenv("AU_ASSETS", str(tmp_path / "missing"))
    assert animate.grain_frames(tmp_path / "overlay") == []


def test_grain_frames_come_from_the_asset_video(tmp_path, monkeypatch):
    import subprocess

    root = tmp_path / "assets" / "raw" / "DEV" / "FILM_FUSION" / "OVERLAYS"
    root.mkdir(parents=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=gray:s=320x180:d=1:r=24",
            "-vf",
            "noise=alls=60:allf=t",
            str(root / "16mm FILM GRAIN.mp4"),
        ],
        check=True,
    )
    monkeypatch.setenv("AU_ASSETS", str(tmp_path / "assets"))
    fr = animate.grain_frames(tmp_path / "overlay", n=6)
    assert len(fr) == 6
    im = Image.open(fr[0])
    assert im.mode == "RGBA" and im.size == (W, H) and np.asarray(im)[..., 3].max() <= 90
    assert animate.grain_frames(tmp_path / "overlay", n=6) == fr  # cached
    assert math.isfinite(len(fr))
