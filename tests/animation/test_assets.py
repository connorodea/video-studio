import json
import subprocess

import pytest

from video_studio.animation import assets, cli, finish, formats, media
from video_studio.animation import motion as mo

W, H = 320, 180
# a warm cube: red channel out = 1 everywhere (so a blue test picture turns magenta)
RED_CUBE = "LUT_3D_SIZE 2\n" + "".join(f"1 {g} {b}\n" for b in (0, 1) for g in (0, 1) for r in (0, 1))


def ff(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def clip(path, src, secs):
    ff("-f", "lavfi", "-i", src, "-t", str(secs), "-pix_fmt", "yuv420p", str(path))


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(mo, "W", W)
    monkeypatch.setattr(mo, "H", H)


@pytest.fixture
def lib_root(tmp_path, monkeypatch):
    r = tmp_path / "assets"
    (r / "raw/A/LUTS/Cinematic Tones").mkdir(parents=True)
    (r / "raw/B/LUTS").mkdir(parents=True)
    (r / "raw/A/LUTS/Cinematic Tones/Cinematic Tones 01.cube").write_text(RED_CUBE)
    (r / "raw/B/LUTS/copy of tones.cube").write_text(RED_CUBE)  # same bytes: one entry
    (r / "raw/A/OVERLAYS").mkdir(parents=True)
    clip(r / "raw/A/OVERLAYS/16mm FILM GRAIN.mp4", f"nullsrc=s={W}x{H}:r=24,geq=random(1)*255:128:128", 1)
    (r / "raw/A/TRANSITIONS").mkdir(parents=True)
    clip(r / "raw/A/TRANSITIONS/Film Burn Transition 2.mp4", f"color=c=0x884400:s={W}x{H}:r=24", 0.5)
    (r / "raw/A/BG_MUSIC").mkdir(parents=True)
    ff("-f", "lavfi", "-i", "sine=f=220:d=40", str(r / "raw/A/BG_MUSIC/dark_meditations.wav"))
    (r / "raw/ODEA/Spotify_SongsForVideoEditing").mkdir(parents=True)
    ff(
        "-f",
        "lavfi",
        "-i",
        "sine=f=330:d=40",
        str(r / "raw/ODEA/Spotify_SongsForVideoEditing/Bob Moses - The Blame.wav"),
    )
    (r / "raw/ODEA/Music - Audio Recordings").mkdir(parents=True)
    ff(
        "-f",
        "lavfi",
        "-i",
        "sine=f=440:d=40",
        str(r / "raw/ODEA/Music - Audio Recordings/Nowhere Man - The Beatles - Take V1.wav"),
    )
    ff(
        "-f",
        "lavfi",
        "-i",
        "sine=f=550:d=40",
        str(r / "raw/ODEA/Music - Audio Recordings/Lost in the Echo - Connor O'Dea - Take V1.wav"),
    )
    (r / "raw/webshare proxy.txt").write_text("user:pass@host")
    monkeypatch.setenv("AU_ASSETS", str(r))
    return r


def test_scan_dedupes_and_categorises(lib_root):
    lib = assets.scan(lib_root, log=lambda *a: None)
    luts = [e for e in lib["items"] if e["category"] == "lut"]
    assert len(luts) == 1 and len(luts[0]["paths"]) == 2
    assert "cinematic" in luts[0]["tags"]
    cats = {e["name"]: e["category"] for e in lib["items"]}
    assert cats["16mm FILM GRAIN.mp4"] == "overlay" and cats["Film Burn Transition 2.mp4"] == "transition"
    assert not any("proxy" in e["name"] for e in lib["items"])  # a credential file is never indexed
    ov = next(e for e in lib["items"] if e["category"] == "overlay")
    assert ov["has_alpha"] is False and ov["fps"] == 24 and abs(ov["duration"] - 1) < 0.1 and "grain" in ov["tags"]


def test_music_rights(lib_root):
    lib = assets.scan(lib_root, log=lambda *a: None)
    r = {e["name"]: e["rights"] for e in lib["items"] if e["category"] == "music"}
    assert r["Bob Moses - The Blame.wav"] == "unlicensed"
    assert r["Nowhere Man - The Beatles - Take V1.wav"] == "unlicensed"
    assert r["Lost in the Echo - Connor O'Dea - Take V1.wav"] == "own"
    assert r["dark_meditations.wav"] == "own"


def test_pick_never_returns_unlicensed(lib_root):
    lib = assets.scan(lib_root, log=lambda *a: None)
    for seed in "abcdefgh":
        e = assets.pick("music", [], seed=seed, lib=lib)
        assert e["rights"] != "unlicensed"
    assert assets.pick("music", ["bed", "ambient"], lib=lib)["name"] == "dark_meditations.wav"
    assert assets.pick("lut", ["nonexistent"], lib=lib) is None


def test_rescan_reuses_hashes(lib_root, monkeypatch):
    assets.scan(lib_root, log=lambda *a: None)
    monkeypatch.setattr(assets, "sha256", lambda p: (_ for _ in ()).throw(AssertionError("rehashed")))
    assert assets.scan(lib_root, log=lambda *a: None)["distinct"] > 0


def test_cli_list_and_show(lib_root, capsys):
    assets.scan(lib_root, log=lambda *a: None)
    assert cli.main(["assets", "list", "--category", "lut"]) == 0
    assert "Cinematic Tones 01.cube" in capsys.readouterr().out
    assert cli.main(["assets", "show", "grain"]) == 0
    assert json.loads(capsys.readouterr().out)["category"] == "overlay"
    assert cli.main(["assets", "show", "zzz-nothing"]) == 1


def test_format_asset_blocks_are_tag_lists():
    for n in ("short_reflection", "long_listicle"):
        a = formats.load(n)["assets"]
        assert isinstance(a["lut"], list) and isinstance(a["overlay"], list) and isinstance(a["music"], list)
        assert 0 < a["overlay_opacity"] <= 1
        assert not any("/" in t for k in ("lut", "overlay", "music") for t in a[k])  # tags, never paths


def test_music_for_prefers_given_then_library(lib_root):
    assets.scan(lib_root, log=lambda *a: None)
    fmt = formats.load("short_reflection")
    assert finish.music_for(fmt, "mine.mp3") == "mine.mp3"
    assert finish.music_for(fmt, None).endswith("dark_meditations.wav")


def test_boundaries_only_between_long_enough_beats():
    segs = [
        {"kind": "card", "start": 0, "seconds": 5},
        {"kind": "beat", "start": 5, "seconds": 8},
        {"kind": "beat", "start": 13, "seconds": 1},
        {"kind": "beat", "start": 14, "seconds": 9},
    ]
    assert finish.boundaries(segs) == [14]


def stats(video, vf):
    """Mean R,G,B (0-255) of the first frame after `vf`."""
    raw = subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-i",
            str(video),
            "-vf",
            vf,
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    px = [raw[i : i + 3] for i in range(0, len(raw), 3)]
    return [sum(p[c] for p in px) / len(px) for c in range(3)]


def test_apply_grades_and_blends(lib_root, small, tmp_path):
    lib = assets.scan(lib_root, log=lambda *a: None)
    silent = tmp_path / "silent.mp4"
    clip(silent, f"color=c=0x0000a0:s={W}x{H}:r=24", 6)
    segs = [{"kind": "beat", "start": 0, "seconds": 3}, {"kind": "beat", "start": 3, "seconds": 3}]
    fmt = {
        "name": "t",
        "assets": {
            "lut": ["cinematic"],
            "overlay": ["grain"],
            "overlay_opacity": 0.5,
            "transition": ["film-burn"],
            "transition_opacity": 1.0,
        },
    }
    out = finish.apply(silent, segs, fmt, tmp_path, lib=lib, log=lambda *a: None)
    assert out.name == "silent_finished.mp4" and abs(media.duration(out) - 6) < 0.2
    meta = json.loads((tmp_path / "finish.json").read_text())
    assert meta["transition_points"] == 1 and meta["lut"].endswith(".cube")
    before = stats(silent, "null")
    after = stats(out, "null")
    assert before[0] < 10 and after[0] > 200  # the cube drove red to full
    mid = stats(out, "select=gte(t\\,3)")  # at the cut the orange burn is screened in
    assert mid[1] > after[1] - 1  # never darker than the graded picture (screen only adds light)


def test_apply_without_matching_assets_returns_input(lib_root, small, tmp_path):
    lib = assets.scan(lib_root, log=lambda *a: None)
    silent = tmp_path / "silent.mp4"
    clip(silent, f"color=c=black:s={W}x{H}:r=24", 1)
    out = finish.apply(silent, [], {"name": "t", "assets": {"lut": ["nope"]}}, tmp_path, lib=lib, log=lambda *a: None)
    assert out == silent


def test_unusable_override_is_an_error(lib_root, tmp_path):
    lib = assets.scan(lib_root, log=lambda *a: None)
    with pytest.raises(RuntimeError):
        finish.choose({"name": "t"}, lut="not-a-lut", lib=lib)


def test_trial_fonts_are_unlicensed():
    assert assets.rights_for("raw/x/EastmanRomanTrial-Bold.otf", "font") == "unlicensed"
    assert assets.rights_for("raw/x/CFJohnDoePERSONALUSE-Regula.ttf", "font") == "unlicensed"
    assert assets.rights_for("raw/x/Inter-Regular.ttf", "font") == "own"
