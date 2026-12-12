"""Tests for the `pixel` motion engine (patch-gg/pixelfx, MIT) and `video-studio motion` CLI."""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
from pathlib import Path

import jsonschema
import numpy as np
import pytest
from PIL import Image

from video_studio import cli
from video_studio.graphics.render import RenderResult
from video_studio.motion import ENGINES, get_engine
from video_studio.motion.base import MotionResult, MotionSpecError
from video_studio.motion.engines import pixel as pixel_mod

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def _probe_video(path: Path) -> tuple[dict, dict]:
    assert FFPROBE is not None
    out = subprocess.run(
        [
            FFPROBE,
            "-v",
            "error",
            "-count_frames",
            "-show_entries",
            "format=duration,size:stream=codec_name,width,height,pix_fmt,nb_read_frames",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(out.stdout)
    return payload["format"], payload["streams"][0]


def _extract_frame_rgb(path: Path, timestamp_s: float) -> np.ndarray:
    assert FFMPEG is not None
    proc = subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-ss",
            f"{timestamp_s:.3f}",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "png",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
    )
    with Image.open(io.BytesIO(proc.stdout)) as img:
        return np.asarray(img.convert("RGB"), dtype=np.int16)


def _mean_frame_diff(a: np.ndarray, b: np.ndarray) -> float:
    assert a.shape == b.shape
    return float(np.mean(np.abs(a - b)))


# --- Registry, contract, licensing, and safety (offline, no browser) -------------------------------------------


def test_registry_registers_pixel_engine():
    assert ENGINES["pixel"] == "video_studio.motion.engines.pixel:Engine"
    engine = get_engine("pixel")
    assert engine.name == "pixel"
    assert engine.license == "MIT"
    assert "pixelfx" in engine.summary.lower()


def test_registry_rejects_unknown_engine():
    with pytest.raises(KeyError, match="unknown motion engine"):
        get_engine("does-not-exist")


def test_vendored_pixelfx_license_and_mit_only_files():
    license_text = pixel_mod.LICENSE_FILE.read_text(encoding="utf-8")
    assert "MIT License" in license_text
    assert "Copyright (c) 2026 Patch" in license_text
    assert (pixel_mod.ASSETS_DIR / "NOTICE.md").is_file()

    # Ensure no proprietary font files (gallery/fonts) were vendored.
    forbidden_exts = {".ttf", ".otf", ".woff", ".woff2"}
    for path in pixel_mod.ASSETS_DIR.rglob("*"):
        assert path.suffix.lower() not in forbidden_exts, f"forbidden font asset vendored: {path}"

    # Ensure every vendored JS module import resolves inside ASSETS_DIR.
    imp_re = re.compile(r"""(?:import|export)\s+[^'"]*?from\s+['"]([^'"]+)['"]""")
    js_files = sorted(pixel_mod.ASSETS_DIR.rglob("*.js"))
    assert len(js_files) >= 30
    root = pixel_mod.ASSETS_DIR.resolve()
    for js in js_files:
        for match in imp_re.finditer(js.read_text(encoding="utf-8")):
            spec = match.group(1)
            target = (js.parent / spec).resolve()
            assert target.is_relative_to(root) and target.is_file(), f"broken import {spec} in {js}"

    notices = (Path(__file__).resolve().parents[1] / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "patch-gg/pixelfx" in notices
    assert "MIT" in notices


def test_available_reports_missing_dependencies_without_crashing(monkeypatch):
    engine = get_engine("pixel")
    monkeypatch.setattr(pixel_mod, "browser_status", lambda: (False, "Chromium missing"))
    ok, reason = engine.available()
    assert ok is False
    assert "Chromium missing" in reason

    monkeypatch.setattr(pixel_mod, "browser_status", lambda: (True, ""))
    monkeypatch.setattr(pixel_mod.shutil, "which", lambda _name: None)
    ok, reason = engine.available()
    assert ok is False
    assert "ffmpeg" in reason


def test_templates_and_json_schemas_are_valid():
    engine = get_engine("pixel")
    templates = engine.templates()
    ids = [t["id"] for t in templates]
    assert ids == ["pixel_title", "pixel_scene", "pixel_transition"]
    for tpl in templates:
        assert isinstance(tpl["summary"], str) and tpl["summary"]
        jsonschema.Draft7Validator.check_schema(tpl["params"])


@pytest.mark.parametrize(
    "spec",
    [
        {
            "template": "pixel_title",
            "params": {
                "title": "LEVEL UP",
                "subtitle": "RETRO ARCADE",
                "backdrop": "sky",
                "effect": "fireflies",
                "animation": "bounce",
                "color": "#ffe066",
                "accent": "#3cc8ff",
                "outline": "#141019",
                "scale": 2,
                "glow": 1.2,
            },
        },
        {
            "template": "pixel_scene",
            "params": {
                "backdrop": "ground",
                "weather": "rain",
                "ground_y": 0.78,
                "caption": "NIGHT CAMP",
                "sprites": [
                    {"kind": "campfire", "x": 0.5, "y": 0.78},
                    {"kind": "slime", "x": 0.25, "y": 0.8, "flip": True, "phase": 0.4},
                    {"kind": "bat", "x": 0.7, "y": 0.3, "palette": ["#0c0912", "#382645", "#b88fb0"]},
                    {"kind": "hero", "x": 0.4, "y": 0.78},
                ],
            },
        },
        {
            "template": "pixel_transition",
            "width": 640,
            "height": 360,
            "fps": 30,
            "duration_s": 2.5,
            "seed": 7,
            "params": {
                "style": "iris",
                "color": "#0b0a10",
                "from_backdrop": "sky",
                "to_backdrop": "ground",
                "label_from": "ACT 1",
                "label_to": "ACT 2",
            },
        },
    ],
)
def test_validate_and_build_html_accepts_valid_specs(spec):
    engine = pixel_mod.Engine()
    engine.validate(spec)
    tpl = next(t for t in engine.templates() if t["id"] == spec["template"])
    jsonschema.validate(spec["params"], tpl["params"])

    html, meta = engine.build_html(spec)
    assert meta["engine"] == "pixel"
    assert meta["template"] == spec["template"]
    assert '<script type="importmap">' in html
    assert "data:text/javascript;base64," in html
    assert "http://" not in html and "https://" not in html
    assert len(html) < 500_000


def test_build_html_escapes_script_breakout_in_user_strings():
    engine = pixel_mod.Engine()
    payload = "</script><script>alert(1)</script>"
    html, _ = engine.build_html({"template": "pixel_title", "params": {"title": payload}})
    assert "<script>alert(1)</script>" not in html
    assert "\\u003c/script>" in html


@pytest.mark.parametrize(
    ("spec", "expected_path"),
    [
        ("not-an-object", "/"),
        ({"template": "unknown_tpl"}, "/template"),
        ({"template": "pixel_title", "bogus": 1, "params": {"title": "OK"}}, "/bogus"),
        ({"template": "pixel_title", "width": 641, "params": {"title": "OK"}}, "/width"),
        ({"template": "pixel_title", "height": 10, "params": {"title": "OK"}}, "/height"),
        ({"template": "pixel_title", "fps": 120, "params": {"title": "OK"}}, "/fps"),
        ({"template": "pixel_title", "duration_s": 0, "params": {"title": "OK"}}, "/duration_s"),
        ({"template": "pixel_title", "params": {}}, "/params/title"),
        ({"template": "pixel_title", "params": {"title": "   "}}, "/params/title"),
        ({"template": "pixel_title", "params": {"title": "OK", "color": "red"}}, "/params/color"),
        ({"template": "pixel_title", "params": {"title": "OK", "animation": "spin"}}, "/params/animation"),
        ({"template": "pixel_title", "params": {"title": "OK", "extra": 1}}, "/params/extra"),
        ({"template": "pixel_scene", "params": {"sprites": []}}, "/params/sprites"),
        ({"template": "pixel_scene", "params": {"sprites": [{"kind": "dragon"}]}}, "/params/sprites/0/kind"),
        ({"template": "pixel_scene", "params": {"sprites": [{"kind": "bat", "x": 1.5}]}}, "/params/sprites/0/x"),
        (
            {"template": "pixel_scene", "params": {"sprites": [{"kind": "bat", "palette": ["#111"]}]}},
            "/params/sprites/0/palette",
        ),
        ({"template": "pixel_transition", "params": {"style": "wipe_unknown"}}, "/params/style"),
        ({"template": "pixel_transition", "params": {"color": "#fff"}}, "/params/color"),
    ],
)
def test_validate_rejects_invalid_specs_with_json_pointers(spec, expected_path):
    engine = pixel_mod.Engine()
    with pytest.raises(MotionSpecError) as exc_info:
        engine.validate(spec)
    paths = [e["path"] for e in exc_info.value.errors]
    assert expected_path in paths


def test_render_delegates_to_sandboxed_graphics_renderer(monkeypatch, tmp_path):
    captured = {}

    def fake_render_scene(scene_spec, out_path):
        captured["scene_spec"] = scene_spec
        captured["out_path"] = out_path
        out_path.write_bytes(b"fake-mp4")
        return RenderResult(
            path=out_path,
            frames=scene_spec.frame_count,
            width=scene_spec.width,
            height=scene_spec.height,
            fps=scene_spec.fps,
        )

    monkeypatch.setattr(pixel_mod, "render_scene", fake_render_scene)
    engine = pixel_mod.Engine()
    out = tmp_path / "out.mp4"
    result = engine.render(
        {
            "template": "pixel_title",
            "width": 1080,
            "height": 1920,
            "fps": 30,
            "duration_s": 3.0,
            "params": {"title": "HI"},
        },
        out,
    )
    assert result.path == out
    assert (result.width, result.height, result.fps, result.duration_s) == (1080, 1920, 30.0, 3.0)
    assert result.meta["frames"] == 90
    assert captured["scene_spec"].width == 1080
    assert captured["scene_spec"].height == 1920


# --- CLI tests (`video-studio motion ...`) ---------------------------------------------------------------------


def test_cli_motion_engines_json_and_table(monkeypatch, capsys):
    monkeypatch.setattr(pixel_mod, "browser_status", lambda: (True, ""))
    monkeypatch.setattr(pixel_mod.shutil, "which", lambda _name: "/usr/bin/fake")

    assert cli.main(["motion", "engines", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    pixel_row = next(r for r in rows if r["name"] == "pixel")
    assert pixel_row["license"] == "MIT"
    assert pixel_row["available"] is True
    assert pixel_row["reason"] == ""

    assert cli.main(["motion", "engines"]) == 0


def test_cli_motion_templates_json_and_unknown_engine(capsys):
    assert cli.main(["motion", "templates", "pixel", "--json"]) == 0
    templates = json.loads(capsys.readouterr().out)
    assert [t["id"] for t in templates] == ["pixel_title", "pixel_scene", "pixel_transition"]

    assert cli.main(["motion", "templates", "no-such-engine"]) == 1
    assert "unknown motion engine" in capsys.readouterr().err


def test_cli_motion_validate_valid_invalid_and_stdin(tmp_path, monkeypatch, capsys):
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"template": "pixel_title", "params": {"title": "HELLO"}}), encoding="utf-8")
    assert cli.main(["motion", "validate", "pixel", str(good), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"valid": True, "engine": "pixel", "template": "pixel_title", "errors": []}

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"template": "pixel_title", "params": {"title": ""}}), encoding="utf-8")
    assert cli.main(["motion", "validate", "pixel", str(bad), "--json"]) == 1
    err_out = json.loads(capsys.readouterr().out)
    assert err_out["valid"] is False
    assert err_out["errors"][0]["path"] == "/params/title"

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"template": "pixel_transition", "params": {}})))
    assert cli.main(["motion", "validate", "pixel", "-", "--json"]) == 0
    stdin_out = json.loads(capsys.readouterr().out)
    assert stdin_out["valid"] is True


def test_cli_motion_render_json_and_error_paths(tmp_path, monkeypatch, capsys):
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps({"template": "pixel_scene", "params": {}}), encoding="utf-8")
    out_file = tmp_path / "scene.mp4"

    class StubEngine:
        name = "pixel"
        summary = "stub"
        license = "MIT"

        def available(self):
            return True, ""

        def validate(self, spec):
            assert spec["template"] == "pixel_scene"

        def render(self, spec, out):
            out.write_bytes(b"mp4-bytes")
            return MotionResult(
                path=out, duration_s=3.0, width=1080, height=1920, fps=30.0, meta={"template": "pixel_scene"}
            )

    monkeypatch.setattr("video_studio.motion.get_engine", lambda _name: StubEngine())
    monkeypatch.setattr(
        "video_studio.cli_motion._ffprobe_summary",
        lambda _path: {"codec_name": "h264", "width": 1080, "height": 1920, "duration_s": 3.0},
    )

    assert cli.main(["motion", "render", "pixel", str(spec_file), "-o", str(out_file), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["engine"] == "pixel"
    assert payload["width"] == 1080 and payload["height"] == 1920
    assert payload["ffprobe"]["codec_name"] == "h264"

    class UnavailableEngine(StubEngine):
        def available(self):
            return False, "Chromium missing"

    monkeypatch.setattr("video_studio.motion.get_engine", lambda _name: UnavailableEngine())
    assert cli.main(["motion", "render", "pixel", str(spec_file), "-o", str(out_file)]) == 1
    assert "Chromium missing" in capsys.readouterr().err


# --- Real 3-second Chromium renders with frame-diff motion proof -----------------------------------------------


@pytest.mark.parametrize(
    ("name", "spec"),
    [
        (
            "pixel_title",
            {
                "template": "pixel_title",
                "width": 360,
                "height": 640,
                "fps": 15,
                "duration_s": 3.0,
                "seed": 42,
                "params": {
                    "title": "PIXEL STUDIO",
                    "subtitle": "PRESS START",
                    "backdrop": "sky",
                    "effect": "fireflies",
                    "animation": "bounce",
                },
            },
        ),
        (
            "pixel_scene",
            {
                "template": "pixel_scene",
                "width": 360,
                "height": 640,
                "fps": 15,
                "duration_s": 3.0,
                "seed": 7,
                "params": {
                    "backdrop": "ground",
                    "weather": "fireflies",
                    "caption": "CAMPFIRE NIGHT",
                    "sprites": [
                        {"kind": "campfire", "x": 0.5, "y": 0.78},
                        {"kind": "slime", "x": 0.28, "y": 0.80},
                        {"kind": "bat", "x": 0.65, "y": 0.30},
                        {"kind": "coin", "x": 0.76, "y": 0.74},
                        {"kind": "hero", "x": 0.36, "y": 0.78},
                    ],
                },
            },
        ),
        (
            "pixel_transition",
            {
                "template": "pixel_transition",
                "width": 360,
                "height": 640,
                "fps": 15,
                "duration_s": 3.0,
                "seed": 3,
                "params": {
                    "style": "diamond_wipe",
                    "from_backdrop": "sky",
                    "to_backdrop": "ground",
                    "label_from": "SCENE 1",
                    "label_to": "SCENE 2",
                },
            },
        ),
    ],
)
def test_pixel_3s_render_produces_valid_mp4_with_motion(name, spec, tmp_path):
    engine = get_engine("pixel")
    ok, reason = engine.available()
    if not ok:
        pytest.skip(f"pixel engine unavailable: {reason}")

    out = tmp_path / f"{name}.mp4"
    result = engine.render(spec, out)

    assert out.is_file() and out.stat().st_size > 1024
    assert result.width == 360 and result.height == 640
    assert result.fps == 15.0
    assert result.duration_s == pytest.approx(3.0, abs=0.1)

    fmt, stream = _probe_video(out)
    assert stream["codec_name"] == "h264"
    assert stream["pix_fmt"] == "yuv420p"
    assert (int(stream["width"]), int(stream["height"])) == (360, 640)
    assert int(stream["nb_read_frames"]) == 45
    assert float(fmt["duration"]) == pytest.approx(3.0, abs=0.15)

    # Frame diff across early, middle, and late frames proves genuine animation motion.
    f_early = _extract_frame_rgb(out, 0.1)
    f_mid = _extract_frame_rgb(out, 1.5)
    f_late = _extract_frame_rgb(out, 2.8)
    diff_early_mid = _mean_frame_diff(f_early, f_mid)
    diff_mid_late = _mean_frame_diff(f_mid, f_late)
    diff_early_late = _mean_frame_diff(f_early, f_late)
    assert max(diff_early_mid, diff_mid_late, diff_early_late) > 1.0, (
        f"expected visible motion across 3s render for {name}; "
        f"diffs=({diff_early_mid:.2f}, {diff_mid_late:.2f}, {diff_early_late:.2f})"
    )
