from pathlib import Path

from PIL import Image

from animationunlimited import formats, media, render
from animationunlimited import motion as mo
from animationunlimited.director import Director


def test_frames_stay_in_sync_with_audio():
    secs = [10.03, 12.51, 7.7]
    f = mo.frames_per_beat(secs)
    assert all(n % mo.STEP == 0 for n in f)
    assert abs(sum(f) - sum(secs) * mo.FPS) <= mo.STEP


def test_motions_never_show_the_frame_edge():
    for m in formats.load("contemplative_ink")["motions"]:
        for t in (0, 0.5, 1):
            s, dx, dy = mo.pose(m, t)
            assert s * mo.W / 2 - abs(dx) >= mo.W / 2 - 1, (m, t)
            assert s * mo.H / 2 - abs(dy) >= mo.H / 2 - 1, (m, t)


def test_toonz_script_builds_every_drawing_in_opentoonz(tmp_path):
    beats = [{"frame_image": "/a.png", "motion": "zoom_in"}, {"frame_image": "/b.png", "motion": "pan_left"}]
    js = render.toonz_script(beats, [48, 24], tmp_path / "v.tnz", tmp_path)
    assert 'new ImageBuilder(W, H, "Raster")' in js
    assert "new Transform().scale(q[0]).translate(q[1], q[2])" in js
    assert '"name": "beat_01"' in js and '"src": "/b.png"' in js
    assert f's.save("{tmp_path / "v.tnz"}")' in js


def test_director_rejects_storyboard_with_missing_images(tmp_path):
    d = Director(formats.load("contemplative_ink"), tmp_path, 5, log=lambda *_: None)
    d.images["beat_01"] = tmp_path / "x.png"
    problems = d.check({"beats": [{"narration": "a", "image": "beat_01", "motion": "zoom_in"},
                                  {"narration": "b", "image": "beat_02", "motion": "spin"}]})
    assert any("beat_02" in p for p in problems) and any("spin" in p for p in problems)


def test_preview_render_and_thumbnail(tmp_path: Path):
    img = tmp_path / "a.png"
    Image.new("RGB", (1024, 576), "white").save(img)
    (tmp_path / "images").mkdir()
    silent = render.preview([{"image": str(img), "motion": "zoom_in"}], [12], tmp_path)
    assert media.duration(silent) > 0.4
    thumb = media.thumbnail(img, "It's ALREADY Done", tmp_path / "t.png", {})
    assert Image.open(thumb).size == (1280, 720)
