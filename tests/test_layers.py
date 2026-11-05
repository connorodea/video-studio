import json
import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from animationunlimited import layers
from animationunlimited import motion as mo

W, H = mo.W, mo.H
FIG = (860, 300, 1060, 900)  # figure box: head to feet


def scene(path: Path, figure: bool = True) -> Path:
    """Sky, textured hills, field, foreground and (optionally) a red figure."""
    rng = np.random.default_rng(3)
    a = np.zeros((H, W, 3), np.uint8)
    a[:400] = (90, 130, 200)
    a[400:600] = (40, 90, 60)
    a[600:850] = (70, 130, 80)
    a[850:] = (110, 80, 50)
    a = np.clip(a + rng.integers(-18, 18, a.shape), 0, 255).astype(np.uint8)
    im = Image.fromarray(a)
    if figure:
        ImageDraw.Draw(im).rectangle(FIG, fill=(200, 30, 30))
    im.save(path)
    return path


def fake_depth(rgb):
    """Near = bottom of the picture; the figure is mid-depth."""
    d = np.tile(np.linspace(0.0, 1.0, rgb.shape[0], dtype=np.float32)[:, None], (1, rgb.shape[1]))
    d[FIG[1]:FIG[3], FIG[0]:FIG[2]] = 0.55
    return d


def fake_matte(rgb):
    m = np.zeros(rgb.shape[:2], np.float32)
    m[FIG[1]:FIG[3], FIG[0]:FIG[2]] = 1.0
    return m


def no_matte(rgb):
    return np.zeros(rgb.shape[:2], np.float32)


def split(tmp_path, **kw):
    src = scene(tmp_path / "ref.png", kw.pop("figure", True))
    return layers.split(src, tmp_path / "L", depth_fn=fake_depth, matte_fn=kw.pop("matte_fn", fake_matte), **kw)


def over(ls):
    out = np.zeros((H, W, 3), np.float32)
    for e in ls:
        px = np.asarray(Image.open(e["file"]).convert("RGBA"), np.float32)
        a = px[..., 3:] / 255
        out = px[..., :3] * a + out * (1 - a)
    return out


def test_three_to_five_layers_back_to_front(tmp_path):
    ls = split(tmp_path)
    assert 3 <= len(ls) <= 5
    assert [e["order"] for e in ls] == list(range(len(ls)))
    depths = [e["depth"] for e in ls]
    assert depths == sorted(depths)
    assert ls[0]["kind"] == "far" and "figure" in [e["kind"] for e in ls]


def test_layers_are_full_frame_rgba_with_masks_and_manifest(tmp_path):
    ls = split(tmp_path)
    for e in ls:
        im, mk = Image.open(e["file"]), Image.open(e["mask"])
        assert im.mode == "RGBA" and im.size == (W, H)
        assert mk.mode == "L" and mk.size == (W, H)
        assert np.array_equal(np.asarray(im)[..., 3], np.asarray(mk))
    assert json.loads((tmp_path / "L" / "layers.json").read_text()) == ls
    assert layers.load(tmp_path / "L") == ls


def test_far_layer_is_opaque_and_has_no_figure_hole(tmp_path):
    far = split(tmp_path)[0]
    px = np.asarray(Image.open(far["file"]).convert("RGBA"), np.float32)
    assert px[..., 3].min() == 255
    box = px[FIG[1] + 40:FIG[3] - 40, FIG[0] + 40:FIG[2] - 40, :3].mean(axis=(0, 1))
    assert not (box[0] > 150 and box[1] < 80)  # not the red figure: it was in-painted from its surroundings


def test_figure_layer_cuts_out_the_figure_and_anchors_at_the_feet(tmp_path):
    fig = next(e for e in split(tmp_path) if e["kind"] == "figure")
    a = np.asarray(Image.open(fig["mask"]))
    assert a[600, 960] >= 250 and a[100, 100] == 0 and a[600, 400] == 0
    assert abs(fig["anchor"][0] - 960) < 12 and abs(fig["anchor"][1] - FIG[3]) < 12
    assert 0.0 < fig["depth"] < 1.0


def test_stack_recomposes_the_reference(tmp_path):
    src = scene(tmp_path / "ref.png")
    ls = layers.split(src, tmp_path / "L", depth_fn=fake_depth, matte_fn=fake_matte)
    err = np.abs(over(ls) - np.asarray(Image.open(src).convert("RGB"), np.float32)).mean()
    assert err < 6.0, err


def test_no_figure_gives_depth_layers_only(tmp_path):
    ls = split(tmp_path, figure=False, matte_fn=no_matte)
    assert "figure" not in [e["kind"] for e in ls] and len(ls) >= 3


def test_full_frame_matte_is_rejected_as_no_figure(tmp_path):
    ls = split(tmp_path, matte_fn=lambda rgb: np.ones(rgb.shape[:2], np.float32))
    assert "figure" not in [e["kind"] for e in ls]


def test_flat_depth_falls_back_to_vertical_bands(tmp_path):
    src = scene(tmp_path / "ref.png", figure=False)
    ls = layers.split(src, tmp_path / "L", depth_fn=lambda rgb: np.full(rgb.shape[:2], 0.5, np.float32),
                      matte_fn=no_matte)
    assert len(ls) >= 3


def test_four_bands_make_five_layers_with_a_figure(tmp_path):
    assert len(split(tmp_path, bands=4)) == 5


def test_deterministic(tmp_path):
    src = scene(tmp_path / "ref.png")
    a, b = (layers.split(src, tmp_path / d, depth_fn=fake_depth, matte_fn=fake_matte) for d in "ab")
    for x, y in zip(a, b):
        assert np.array_equal(np.asarray(Image.open(x["file"])), np.asarray(Image.open(y["file"])))


def test_off_size_reference_is_cover_cropped(tmp_path):
    Image.new("RGB", (640, 360), (50, 60, 70)).save(tmp_path / "small.png")
    ls = layers.split(tmp_path / "small.png", tmp_path / "L", depth_fn=fake_depth, matte_fn=no_matte)
    assert Image.open(ls[0]["file"]).size == (W, H)


MODELS = layers.models_dir()
needs_models = pytest.mark.skipif(not all((MODELS / f).exists() for f in layers.MODEL_FILES.values()),
                                  reason="local ONNX models not installed (see docs/ANIMATION.md)")


@needs_models
def test_real_models_run_on_a_synthetic_scene(tmp_path):
    ls = layers.split(scene(tmp_path / "ref.png"), tmp_path / "L")
    assert 3 <= len(ls) <= 5 and all(Path(e["file"]).exists() for e in ls)
