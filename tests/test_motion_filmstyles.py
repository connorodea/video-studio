"""Tests for the `filmstyles` motion engine and all 12 MIT-adapted HTML/Canvas/JS styles."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageStat

from video_studio.motion import ENGINES, get_engine
from video_studio.motion.base import MotionResult, MotionSpecError
from video_studio.motion.engines.filmstyles import Engine
from video_studio.motion.engines.filmstyles_templates import STYLE_NAMES, build_html, resolve_palette

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
NODE = shutil.which("node")


def _base_spec(style_id: str = "art-deco", **overrides) -> dict:
    spec = {
        "template": style_id,
        "title": "Signals From Tomorrow",
        "lines": ["First beat on the wire", "Second beat locks the frame"],
        "duration_s": 3.0,
    }
    spec.update(overrides)
    return spec


def _probe_video(path: Path) -> dict:
    proc = subprocess.run(
        [
            FFPROBE,
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_name,width,height,nb_frames",
            "-select_streams",
            "v:0",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def _extract_frame(video: Path, at_s: float, out_png: Path) -> Image.Image:
    subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-y",
            "-ss",
            f"{at_s:.3f}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            str(out_png),
        ],
        check=True,
    )
    with Image.open(out_png) as img:
        return img.convert("RGB").copy()


# --- Registry & metadata ----------------------------------------------------------------------------------------


def test_registry_loads_filmstyles_lazily():
    assert "filmstyles" in ENGINES
    engine = get_engine("filmstyles")
    assert isinstance(engine, Engine)
    assert engine.name == "filmstyles"
    assert engine.license == "MIT"
    assert engine.summary


def test_registry_rejects_unknown_engine():
    with pytest.raises(KeyError, match="unknown motion engine"):
        get_engine("does-not-exist")


def test_templates_lists_twelve_distinct_styles():
    engine = Engine()
    templates = engine.templates()
    assert len(templates) == 12
    ids = [t["id"] for t in templates]
    assert ids == list(STYLE_NAMES)
    assert len(set(ids)) == 12
    for item in templates:
        assert item["summary"] and len(item["summary"]) >= 20
        schema = item["params"]
        assert schema["type"] == "object"
        assert set(schema["required"]) == {"template", "title", "lines", "duration_s"}
        assert schema["properties"]["template"]["const"] == item["id"]


def test_available_reports_missing_ffmpeg(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda cmd: None if cmd == "ffmpeg" else "/usr/bin/ffprobe")
    ok, reason = Engine().available()
    assert not ok
    assert "ffmpeg" in reason


def test_available_reports_missing_browser(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    monkeypatch.setattr("video_studio.graphics.render.browser_status", lambda: (False, "no chromium"))
    ok, reason = Engine().available()
    assert not ok
    assert "no chromium" in reason


# --- Validation & safety ----------------------------------------------------------------------------------------


def test_validate_accepts_valid_specs_and_palette_forms():
    engine = Engine()
    engine.validate(_base_spec())
    engine.validate(_base_spec(palette={"bg": "#111", "fg": "#fafafa", "accent": "#ff3366"}))
    engine.validate(_base_spec(palette=["#101010", "#f0f0f0", "#e63946"]))
    engine.validate(_base_spec(width=1080, height=1920, fps=30))
    engine.validate(_base_spec(lines=[]))


@pytest.mark.parametrize(
    ("spec", "expected_path"),
    [
        ("not-a-dict", ""),
        (_base_spec(extra_field=1), "/extra_field"),
        (_base_spec(template="unknown-style"), "/template"),
        (_base_spec(title="   "), "/title"),
        (_base_spec(title="x" * 201), "/title"),
        (_base_spec(lines="not-a-list"), "/lines"),
        (_base_spec(lines=[""]), "/lines/0"),
        (_base_spec(lines=["ok"] * 13), "/lines"),
        (_base_spec(duration_s=0), "/duration_s"),
        (_base_spec(duration_s=-1.5), "/duration_s"),
        (_base_spec(duration_s=121.0), "/duration_s"),
        (_base_spec(duration_s=True), "/duration_s"),
        (_base_spec(palette={"bg": "red"}), "/palette/bg"),
        (_base_spec(palette={"unknown": "#ffffff"}), "/palette/unknown"),
        (_base_spec(palette=["#ffffff"]), "/palette"),
        (_base_spec(palette=["#ffffff", "nothex"]), "/palette/1"),
        (_base_spec(palette=123), "/palette"),
        (_base_spec(width=641), "/width"),
        (_base_spec(height=100), "/height"),
        (_base_spec(fps=0), "/fps"),
        (_base_spec(fps=61), "/fps"),
    ],
)
def test_validate_rejects_invalid_specs(spec, expected_path):
    engine = Engine()
    with pytest.raises(MotionSpecError) as excinfo:
        engine.validate(spec)  # type: ignore[arg-type]
    paths = [e["path"] for e in excinfo.value.errors]
    assert expected_path in paths


def test_html_is_self_contained_and_escapes_script_injection():
    evil_title = '</script><img src=x onerror="alert(1)">'
    html = build_html(
        style_id="ascii-crt",
        title=evil_title,
        lines=["line </script> one"],
        palette=resolve_palette("ascii-crt", None),
        duration_s=3.0,
        width=540,
        height=960,
    )
    assert "</script><img" not in html
    assert "\\u003c/script>" in html
    assert "http://" not in html
    assert "https://" not in html


@pytest.mark.skipif(NODE is None, reason="node not on PATH")
@pytest.mark.parametrize("style_id", STYLE_NAMES)
def test_generated_script_passes_node_syntax_check(style_id, tmp_path):
    html = build_html(
        style_id=style_id,
        title="Syntax Check Title",
        lines=["Line one", "Line two"],
        palette=resolve_palette(style_id, None),
        duration_s=3.0,
        width=540,
        height=960,
    )
    match = re.search(r"<script>\n(.*)\n</script>", html, re.S)
    assert match is not None
    script_file = tmp_path / f"{style_id}.js"
    script_file.write_text(match.group(1), encoding="utf-8")
    proc = subprocess.run([NODE, "--check", str(script_file)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


# --- Real 3s sandboxed Chromium render per style ----------------------------------------------------------------


def _chromium_available() -> tuple[bool, str]:
    return Engine().available()


@pytest.mark.parametrize("style_id", STYLE_NAMES)
def test_render_3s_non_black_frames_for_each_style(style_id, tmp_path):
    ok, reason = _chromium_available()
    if not ok:
        pytest.skip(f"filmstyles renderer unavailable: {reason}")

    engine = Engine()
    out_mp4 = tmp_path / f"{style_id}.mp4"
    spec = _base_spec(
        style_id,
        title=f"{style_id.replace('-', ' ').title()} Demo",
        lines=["Deterministic virtual clock", "Pure MIT canvas templates"],
        duration_s=3.0,
        width=360,
        height=640,
        fps=10,
    )
    result = engine.render(spec, out_mp4)
    assert isinstance(result, MotionResult)
    assert result.path == out_mp4
    assert out_mp4.is_file() and out_mp4.stat().st_size > 1024
    assert (result.width, result.height, result.fps, result.duration_s) == (360, 640, 10.0, 3.0)
    assert result.meta["template"] == style_id

    probed = _probe_video(out_mp4)
    stream = probed["streams"][0]
    assert stream["codec_name"] == "h264"
    assert (int(stream["width"]), int(stream["height"])) == (360, 640)
    assert float(probed["format"]["duration"]) == pytest.approx(3.0, abs=0.2)

    # Verify early, mid, and late frames are non-black and show motion across time
    f_start = _extract_frame(out_mp4, 0.1, tmp_path / f"{style_id}_start.png")
    f_mid = _extract_frame(out_mp4, 1.5, tmp_path / f"{style_id}_mid.png")
    f_end = _extract_frame(out_mp4, 2.7, tmp_path / f"{style_id}_end.png")

    for label, img in (("start", f_start), ("mid", f_mid), ("end", f_end)):
        stat = ImageStat.Stat(img)
        mean_luma = sum(stat.mean) / 3.0
        max_channel = max(hi for _, hi in stat.extrema)
        assert mean_luma > 4.0 and max_channel > 40, (
            f"{style_id} {label} frame looks black (mean={mean_luma:.2f}, max={max_channel})"
        )

    diff_stat = ImageStat.Stat(ImageChops.difference(f_start, f_end))
    assert sum(diff_stat.mean) > 0.25, f"{style_id} frames did not animate between 0.1s and 2.7s"
