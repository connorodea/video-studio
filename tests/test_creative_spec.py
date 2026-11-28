"""Contract and optional real-render checks for the creative SceneSpec adapter."""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest
from pydantic import ValidationError

from video_studio.graphics.creative_spec import CreativeSpec, compile_scene
from video_studio.graphics.render import browser_status, render_scene


def _payload() -> dict:
    return {
        "width": 64,
        "height": 64,
        "fps": 12,
        "frame_count": 12,
        "layers": [
            {
                "kind": "rectangle",
                "id": "box",
                "width": 12,
                "height": 12,
                "color": "#FF0000",
                "end_frame": 12,
                "keyframes": [{"frame": 0, "y": 10}, {"frame": 11, "x": 48, "y": 10}],
            }
        ],
    }


def _text_payload() -> dict:
    data = _payload()
    data["layers"].append(
        {
            "kind": "text",
            "id": "headline",
            "width": 64,
            "height": 32,
            "end_frame": 12,
            "variable": "headline",
        }
    )
    return data


def test_scene_contract_and_frame_selection():
    spec = CreativeSpec.model_validate(_payload())
    full = compile_scene(spec)
    still = compile_scene(spec, still_frame=6)
    assert (full.width, full.height, full.fps, full.frame_count) == (64, 64, 12, 12)
    assert still.frame_count == 1
    assert compile_scene(spec).html == full.html
    for frame in (-1, 12, True, 1.5):
        with pytest.raises(ValueError):
            compile_scene(spec, still_frame=frame)


def test_variables_are_text_not_markup():
    spec = CreativeSpec.model_validate(_text_payload())
    value = '</ScRiPt><script>alert("inert")</script>'
    scene = compile_scene(spec, {"headline": value})
    assert scene.html is not None
    assert value not in scene.html
    match = re.search(r'<script id="creative-data" type="application/json">(.*?)</script>', scene.html, re.S)
    assert match is not None
    data = json.loads(match.group(1))
    assert data["layers"][1]["text"] == value
    assert data["layers"][1].get("variable") is None
    for variables in ({}, {"headline": "ok", "extra": "no"}, {"headline": 42}, {"headline": "a" * 2049}):
        with pytest.raises(ValueError):
            compile_scene(spec, variables)


@pytest.mark.parametrize(
    "change",
    [
        {"width": 63},
        {"height": True},
        {"fps": "12"},
        {"frame_count": 0},
        {"frame_count": 1441},
        {"width": 3840, "height": 2160, "frame_count": 1440},
        {"html": "<script></script>"},
    ],
)
def test_rejects_invalid_canvas_and_unknown_fields(change):
    payload = _payload()
    payload.update(change)
    with pytest.raises(ValidationError):
        CreativeSpec.model_validate(payload)


@pytest.mark.parametrize(
    "change",
    [
        {"end_frame": 13},
        {"start_frame": 12},
        {"keyframes": [{"frame": 1}]},
        {"keyframes": [{"frame": 0}, {"frame": 0}]},
        {"keyframes": [{"frame": 0}, {"frame": 12}]},
        {"keyframes": [{"frame": 0, "opacity": float("nan")}]},
        {"keyframes": [{"frame": 0, "x": True}]},
        {"keyframes": [{"frame": 0, "scale": 0}]},
        {"color": "url(https://example.invalid)"},
        {"src": "/etc/passwd"},
    ],
)
def test_rejects_invalid_layers(change):
    payload = _payload()
    payload["layers"][0].update(change)
    with pytest.raises(ValidationError):
        CreativeSpec.model_validate(payload)


def test_duplicate_layer_ids_rejected():
    payload = _payload()
    payload["layers"] *= 2
    with pytest.raises(ValidationError):
        CreativeSpec.model_validate(payload)


def test_literal_and_variable_mutually_exclusive():
    payload = _text_payload()
    payload["layers"][1]["text"] = "ambiguous"
    with pytest.raises(ValidationError):
        CreativeSpec.model_validate(payload)


@pytest.mark.render
def test_real_motion_frames(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg unavailable")
    ok, reason = browser_status()
    if not ok:
        pytest.skip(f"Chromium unavailable: {reason}")
    spec = CreativeSpec.model_validate(_payload())
    out = tmp_path / "motion.mp4"
    result = render_scene(compile_scene(spec), out, timeout_s=60)
    assert result.frames == 12
    decoded = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(out), "-vf", r"select=eq(n\,0)+eq(n\,6)+eq(n\,11)",
         "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
        check=True, capture_output=True, timeout=30,
    ).stdout
    frame_bytes = 64 * 64 * 3
    assert len(decoded) == frame_bytes * 3
    for index, x in enumerate((5, 31, 53)):
        offset = index * frame_bytes + (15 * 64 + x) * 3
        r, g, b = decoded[offset:offset + 3]
        assert r > 180 and g < 70 and b < 70
