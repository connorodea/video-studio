import json
import re
import shutil
import subprocess

import numpy as np
import pytest
from PIL import Image

from tests.animation.test_layers import fake_depth, fake_matte, scene
from video_studio.animation import animate, layers, render
from video_studio.animation import motion as mo


@pytest.fixture
def split_beat(tmp_path, monkeypatch):
    """A beat whose picture is already split (synthetic scene, injected models)."""
    src = scene(tmp_path / "ref.png")
    ls = layers.split(src, tmp_path / "images" / "ref_layers", depth_fn=fake_depth, matte_fn=fake_matte)
    return {"kind": "beat", "image": str(src), "frame_image": str(src), "motion": "pan_right", "layers": ls}


def plan_of(js):
    return json.loads(re.search(r"var plan = (\[.*\]);\nvar sprites", js).group(1))


def test_layered_script_has_one_level_and_column_per_layer(tmp_path, split_beat):
    js = render.toonz_script([split_beat], [48], tmp_path / "v.tnz", tmp_path)
    p = plan_of(js)[0]
    assert [l["name"] for l in p["layers"]] == [
        "beat_01_far_lv",
        "beat_01_mid_lv",
        "beat_01_figure_lv",
        "beat_01_near_lv",
    ]
    assert not any(l["name"][-1].isdigit() for l in p["layers"])
    assert all(len(l["poses"]) == 24 and len(l["poses"][0]) == 6 for l in p["layers"])
    assert "s.setCell(row, li, cols[li][Math.floor(k / CH)], k % CH + 1)" in js  # layer li -> column li
    assert "OCOL = 4" in js  # overlay column above the four layers
    assert js.index("lv.save(png)") < js.index("lv.path = png") < js.index("s.save(")
    assert f"CH = {render.CHUNK}" in js and "gc();" in js  # levels are built, saved and freed in chunks
    assert "new Transform();" in js and ".rotate(q[4])" in js  # sway about the feet


def test_figure_gets_a_feet_anchor_in_opentoonz_coordinates(tmp_path, split_beat):
    p = plan_of(render.toonz_script([split_beat], [48], tmp_path / "v.tnz", tmp_path))[0]
    fig = next(l for l in p["layers"] if "figure" in l["name"])
    assert (
        abs(fig["anchor"][0]) < 12 and abs(fig["anchor"][1] - (-(900 - 540))) < 12
    )  # x ~ 0, feet 360 px below centre (y up)
    assert all(l["anchor"] is None for l in p["layers"] if "figure" not in l["name"])


def test_cards_and_unsplit_beats_stay_single_levels(tmp_path, split_beat):
    card = {"kind": "chapter", "frame_image": "/c.png", "motion": "none"}
    p = plan_of(render.toonz_script([card, split_beat], [4, 48], tmp_path / "v.tnz", tmp_path))
    assert p[0]["name"] == "beat_01_lv" and p[0]["src"] == "/c.png" and "layers" not in p[0]
    assert "layers" in p[1] and p[1]["name"] == "beat_02"


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_generated_script_is_valid_javascript(tmp_path, split_beat):
    f = tmp_path / "s.js"
    f.write_text(render.toonz_script([split_beat], [48], tmp_path / "v.tnz", tmp_path, grain=["/g.png"]))
    subprocess.run(["node", "--check", str(f)], check=True, capture_output=True)


def frames_of(video, tmp, n):
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-frames:v", str(n), str(tmp / "f%02d.png")],
        check=True,
    )
    return [np.asarray(Image.open(tmp / f"f{i:02}.png").convert("L"), np.float32) for i in range(1, n + 1)]


def shift(a, b, rows):
    """Horizontal shift in pixels of the texture in `rows` between two frames (phase correlation)."""
    import cv2

    x, y = a[rows], b[rows]
    win = cv2.createHanningWindow((x.shape[1], x.shape[0]), cv2.CV_32F)
    (dx, _), _ = cv2.phaseCorrelate(x, y, win)
    return dx


def test_preview_layers_move_by_depth(tmp_path, split_beat):
    (tmp_path / "images").mkdir(exist_ok=True)
    silent = render.preview([split_beat], [48], tmp_path)
    fr = frames_of(silent, tmp_path, 47)
    far = abs(shift(fr[0], fr[-1], slice(410, 590)))  # hills band: far layer
    near = abs(shift(fr[0], fr[-1], slice(900, 1070)))  # foreground band: near layer
    assert near > far + 20, (far, near)


def test_preview_with_the_same_beat_unsplit_is_a_rigid_slide(tmp_path, split_beat):
    (tmp_path / "images").mkdir(exist_ok=True)
    flat = {k: v for k, v in split_beat.items() if k != "layers"}
    fr = frames_of(render.preview([flat], [48], tmp_path), tmp_path, 47)
    assert abs(shift(fr[0], fr[-1], slice(410, 590)) - shift(fr[0], fr[-1], slice(900, 1070))) <= 4


def test_layerize_sets_layers_and_glow_on_the_brightest_layer(tmp_path, monkeypatch):
    src = scene(tmp_path / "ref.png")
    real = layers.split
    monkeypatch.setattr(layers, "split", lambda s, o, **kw: real(s, o, depth_fn=fake_depth, matte_fn=fake_matte))
    segs = [{"kind": "beat", "image": str(src)}, {"kind": "chapter", "image": str(src)}]
    (tmp_path / "images").mkdir()
    render.layerize(segs, tmp_path, log=lambda *_: None)
    assert "layers" in segs[0] and "layers" not in segs[1]
    lit = animate.brightest(segs[0]["layers"])
    glow = segs[0]["layers"][lit]["glow"]
    assert glow[0] is None and len(glow) == animate.GLOW_LEVELS and all(p for p in glow[1:])


def test_layerize_failure_keeps_the_flat_still_and_says_so(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("model missing")

    monkeypatch.setattr(layers, "split", boom)
    said = []
    segs = [{"kind": "beat", "image": str(scene(tmp_path / "ref.png"))}]
    (tmp_path / "images").mkdir()
    render.layerize(segs, tmp_path, log=said.append)
    assert "layers" not in segs[0] and "FAILED" in said[0] and "model missing" in said[0]


def test_layers_load_rebases_paths_when_the_folder_moved(tmp_path):
    src = scene(tmp_path / "ref.png")
    layers.split(src, tmp_path / "a", depth_fn=fake_depth, matte_fn=fake_matte)
    shutil.move(tmp_path / "a", tmp_path / "b")
    assert all(
        str(tmp_path / "b") in e["file"] and (tmp_path / "b" / e["file"].split("/")[-1]).exists()
        for e in layers.load(tmp_path / "b")
    )


def test_overlay_grain_goes_on_the_top_column_only_when_present(tmp_path, split_beat):
    none = render.toonz_script([split_beat], [48], tmp_path / "v.tnz", tmp_path)
    some = render.toonz_script([split_beat], [48], tmp_path / "v.tnz", tmp_path, grain=["/g0.png", "/g1.png"])
    assert "var grain = [];" in none and '"/g0.png"' in some
    assert mo.W == 1920


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_chunk_names_are_unique_and_never_end_in_a_digit(tmp_path, split_beat):
    js = render.toonz_script([split_beat], [48], tmp_path / "v.tnz", tmp_path)
    fn = re.search(r"function chunkName.*?\n\}", js, re.S).group(0)
    out = subprocess.run(
        [
            "node",
            "-e",
            fn + "; var n = []; for (var c = 0; c < 80; c++) n.push(chunkName('beat_01_far_lv', c));"
            "console.log(JSON.stringify(n));",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    names = json.loads(out)
    assert len(set(names)) == 80 and not any(n[-1].isdigit() for n in names) and names[0] == "beat_01_far_lv"
    assert names[1] == "beat_01_far_a_lv"
