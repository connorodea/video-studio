import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from animationunlimited import formats, particles, render
from animationunlimited import motion as mo


def test_field_is_deterministic_and_per_image():
    spec = {"kind": "fireflies", "density": 14}
    a, b = particles.field(spec, "x:0"), particles.field(spec, "x:0")
    assert a == b and len(a) == 14 and all(len(p) == len(particles.FIELDS) for p in a)
    assert particles.field(spec, "x:1") != a


def test_field_empty_without_spec_or_coverage():
    assert particles.field(None, "s") == [] and particles.field({"kind": "snow"}, "s") == []
    assert particles.field({"kind": "dust", "density": 5, "coverage": 0}, "s") == []


def test_long_format_covers_about_half_of_images():
    spec = formats.load("long_listicle")["particles"]
    hit = sum(bool(particles.field(spec, f"v:{i}")) for i in range(400)) / 400
    assert 0.4 < hit < 0.6
    assert all(particles.field(formats.load("short_reflection")["particles"], f"v:{i}") for i in range(20))


@pytest.mark.parametrize("kind", particles.KINDS)
def test_particles_stay_in_frame_and_levels_in_range(kind):
    fld = particles.field({"kind": kind, "density": 30}, "k")
    for t in [i * 0.37 for i in range(200)]:
        for s, x, y, lv in (particles.at(p, t) for p in fld):
            assert 0 <= x < mo.W and 0 <= y < mo.H
            assert 0 <= s < len(particles.SIZES[kind]) and 0 <= lv < len(particles.LEVELS)


def test_kinds_look_different_and_twinkle():
    sheets = {k: particles.sprite_sheet({"kind": k, "color": "#ffffff"}) for k in particles.KINDS}
    assert max(im.width for im in sheets["dust"].values()) < min(im.width for im in sheets["stars"].values())
    lo, hi = sheets["fireflies"][(1, 0)], sheets["fireflies"][(1, 3)]
    assert hi.getchannel("A").getextrema()[1] > lo.getchannel("A").getextrema()[1] * 2
    star = sheets["stars"][(2, 3)].getchannel("A")
    d = star.width
    assert star.getpixel((d // 2, 1)) > star.getpixel((2, 2))        # four-point glint, not a disc


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_opentoonz_js_matches_python():
    fld = particles.field({"kind": "fireflies", "density": 12}, "parity")
    ts = [0.0, 0.5, 3.14159, 17.25, 40.0]
    js = f"var W={mo.W},H={mo.H};{particles.JS}\nvar P={json.dumps(fld)};var T={json.dumps(ts)};" \
         "console.log(JSON.stringify(P.map(function(p){return T.map(function(t){return partAt(p,t);});})));"
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    for p, row in zip(fld, out):
        for t, got in zip(ts, row):
            s, x, y, lv = particles.at(p, t)
            assert got[0] == s and abs(got[1] - x) < 1e-6 and abs(got[2] - y) < 1e-6 and abs(got[3] - lv) <= 1


def test_toonz_script_pastes_sprites_on_beats_not_cards(tmp_path):
    beats = [{"kind": "intro", "frame_image": "/c.png", "motion": "none"},
             {"kind": "beat", "frame_image": "/a.png", "motion": "none"}]
    spec = {"kind": "dust", "density": 3}
    flds = render.fields(beats, spec, "w")
    assert flds[0] == [] and len(flds[1]) == 3
    js = render.toonz_script(beats, [4, 4], tmp_path / "v.tnz", tmp_path, flds, {"0,0": "/s.png"})
    assert "function partAt" in js and 'b.add(spr[a[0] + "," + a[3]]' in js and '"/s.png"' in js
    plain = render.toonz_script(beats, [4, 4], tmp_path / "v.tnz", tmp_path)
    assert '"parts": []' in plain


def _frames(video: Path, tmp: Path, n: int):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-frames:v", str(n), str(tmp / "f%02d.png")], check=True)
    return [Image.open(tmp / f"f{i:02}.png").convert("L") for i in range(1, n + 1)]


def test_preview_draws_particles_and_none_camera_is_still(tmp_path):
    (tmp_path / "images").mkdir()
    img = tmp_path / "a.png"
    Image.new("RGB", (640, 360), (0, 0, 0)).save(img)
    beats = [{"image": str(img), "motion": "none"}]
    plain = render.preview(beats, [48], tmp_path)
    f0, f1 = _frames(plain, tmp_path, 2)
    assert f0.getextrema()[1] < 25
    assert f0.tobytes() == f1.tobytes()                              # camera "none": nothing moves
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "images").mkdir()
    spec = {"kind": "fireflies", "density": 20, "color": "#ffd070"}
    lit = render.preview(beats, [48], tmp_path / "p", spec=spec)
    g0, g1 = _frames(lit, tmp_path / "p", 2)
    assert g0.getextrema()[1] > 100                                  # sprites are visible on black
    _, late = _frames(lit, tmp_path / "p", 40)[0], _frames(lit, tmp_path / "p", 40)[-1]
    assert g0.tobytes() != late.tobytes()                            # and they move / twinkle


def test_preview_skips_particles_on_cards(tmp_path):
    (tmp_path / "images").mkdir()
    img = tmp_path / "a.png"
    Image.new("RGB", (640, 360), (0, 0, 0)).save(img)
    spec = {"kind": "fireflies", "density": 30, "color": "#ffffff"}
    out = render.preview([{"kind": "chapter", "image": str(img), "motion": "none"}], [24], tmp_path, spec=spec)
    assert _frames(out, tmp_path, 1)[0].getextrema()[1] < 25
