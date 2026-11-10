"""Deterministic headless renderer for HTML / WebGL / D3 scenes (UPS-681 slice 1).

Browser tests need Chromium from the Playwright package in web/ (pnpm install there). They skip with a
reason only when that Chromium cannot launch.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from pydantic import ValidationError

from video_studio.graphics.render import browser_status, render_scene
from video_studio.graphics.scene import MAX_DURATION_S, MAX_FPS, MAX_HEIGHT, MAX_WIDTH, SceneSpec

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="ffmpeg/ffprobe not on PATH")


@pytest.fixture(scope="module")
def chromium():
    ok, reason = browser_status()
    if not ok:
        pytest.skip(f"Chromium unavailable: {reason}")


def _spec(**overrides) -> SceneSpec:
    base = {"template": "bar_chart_d3", "params": {"values": [3, 7, 5, 9], "labels": ["a", "b", "c", "d"]}}
    base.update({"width": 640, "height": 360, "fps": 30, "duration_s": 2.0})
    base.update(overrides)
    return SceneSpec(**base)


def _probe(path: Path) -> dict:
    out = subprocess.run(
        [
            FFPROBE,
            "-v",
            "error",
            "-count_frames",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name,width,height,pix_fmt,nb_read_frames",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out.stdout)["streams"][0]


def _framemd5(path: Path) -> list[str]:
    out = subprocess.run(
        [FFMPEG, "-v", "error", "-i", str(path), "-map", "0:v:0", "-f", "framemd5", "-"],
        capture_output=True,
        text=True,
        check=True,
    )
    return [line.rsplit(",", 1)[-1].strip() for line in out.stdout.splitlines() if line and not line.startswith("#")]


# --- SceneSpec validation (no browser) -------------------------------------------------------------------------


def test_scene_spec_accepts_html_scene():
    spec = SceneSpec(html="<p>hi</p>", width=640, height=360, fps=30, duration_s=2)
    assert spec.html == "<p>hi</p>" and spec.template is None and spec.transparent is False


def test_scene_spec_accepts_template_with_params():
    spec = SceneSpec(template="counter", params={"to": 1000}, width=640, height=360, fps=30, duration_s=2)
    assert spec.template == "counter" and spec.params == {"to": 1000}


def test_scene_spec_accepts_limits_exactly():
    spec = SceneSpec(
        html="<p>x</p>",
        width=MAX_WIDTH,
        height=MAX_HEIGHT,
        fps=MAX_FPS,
        duration_s=MAX_DURATION_S,
    )
    assert (spec.width, spec.height, spec.fps, spec.duration_s) == (3840, 2160, 60, 120)


@pytest.mark.parametrize(
    "overrides",
    [
        {"width": 3842},
        {"height": 2162},
        {"fps": 61},
        {"duration_s": 120.5},
        {"width": 0},
        {"height": 0},
        {"fps": 0},
        {"duration_s": 0},
        {"duration_s": -1},
        {"width": 641},  # yuv420p needs even dimensions
        {"height": 361},
    ],
)
def test_scene_spec_rejects_out_of_limit_values(overrides):
    base = {"html": "<p>x</p>", "width": 640, "height": 360, "fps": 30, "duration_s": 2}
    base.update(overrides)
    with pytest.raises(ValidationError):
        SceneSpec(**base)


def test_scene_spec_requires_exactly_one_source():
    with pytest.raises(ValidationError):
        SceneSpec(html="<p>x</p>", template="counter", width=640, height=360, fps=30, duration_s=2)
    with pytest.raises(ValidationError):
        SceneSpec(width=640, height=360, fps=30, duration_s=2)


def test_scene_spec_rejects_unknown_template_and_fields():
    with pytest.raises(ValidationError):
        SceneSpec(template="not_a_template", width=640, height=360, fps=30, duration_s=2)
    with pytest.raises(ValidationError):
        SceneSpec(html="<p>x</p>", width=640, height=360, fps=30, duration_s=2, bogus=1)


def test_scene_spec_rejects_oversized_html():
    with pytest.raises(ValidationError):
        SceneSpec(html="x" * (1_000_001), width=640, height=360, fps=30, duration_s=2)


def test_render_rejects_transparent_mp4_before_launching_browser(tmp_path):
    spec = SceneSpec(html="<p>x</p>", width=640, height=360, fps=30, duration_s=1, transparent=True)
    with pytest.raises(ValueError, match="transparent"):
        render_scene(spec, tmp_path / "out.mp4")


def test_render_rejects_transparent_webm_until_vp9_alpha_works(tmp_path):
    # Local ffmpeg libvpx drops the alpha channel (checked: yuva420p -> yuv420p), so only ProRes 4444 is accepted.
    spec = SceneSpec(html="<p>x</p>", width=640, height=360, fps=30, duration_s=1, transparent=True)
    with pytest.raises(ValueError, match=r"\.mov"):
        render_scene(spec, tmp_path / "out.webm")


def test_render_rejects_opaque_non_mp4(tmp_path):
    spec = SceneSpec(html="<p>x</p>", width=640, height=360, fps=30, duration_s=1)
    with pytest.raises(ValueError, match=r"\.mp4"):
        render_scene(spec, tmp_path / "out.mov")


# --- browser-backed tests --------------------------------------------------------------------------------------


@pytest.mark.render
@needs_ffmpeg
def test_network_requests_are_blocked(tmp_path, chromium):
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server API
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):  # silence test server
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/probe"
        html = (
            "<html><body><img src='" + url + "?img'>"
            "<script>fetch('" + url + "?fetch').catch(() => {});"
            "new Image().src = '" + url + "?js';</script></body></html>"
        )
        spec = SceneSpec(html=html, width=64, height=64, fps=10, duration_s=0.2)
        render_scene(spec, tmp_path / "net.mp4")
    finally:
        server.shutdown()
        server.server_close()
    assert hits == [], f"scene reached the network: {hits}"


@pytest.mark.render
@needs_ffmpeg
def test_bar_chart_renders_2s_30fps_mp4(tmp_path, chromium):
    out = tmp_path / "bars.mp4"
    result = render_scene(_spec(), out)
    assert out.exists() and out.stat().st_size > 0
    assert result.frames == 60
    stream = _probe(out)
    assert stream["codec_name"] == "h264"
    assert (stream["width"], stream["height"]) == (640, 360)
    assert stream["pix_fmt"] == "yuv420p"
    assert abs(int(stream["nb_read_frames"]) - 60) <= 1


@pytest.mark.render
@needs_ffmpeg
def test_animation_is_real_first_and_last_frames_differ(tmp_path, chromium):
    out = tmp_path / "anim.mp4"
    render_scene(_spec(), out)
    hashes = _framemd5(out)
    assert len(hashes) >= 59
    assert hashes[0] != hashes[-1]


@pytest.mark.render
@needs_ffmpeg
def test_same_spec_renders_identical_frames(tmp_path, chromium):
    first = tmp_path / "a.mp4"
    second = tmp_path / "b.mp4"
    render_scene(_spec(), first)
    render_scene(_spec(), second)
    assert _framemd5(first) == _framemd5(second)


@pytest.mark.render
@needs_ffmpeg
def test_counter_template_counts_up(tmp_path, chromium):
    spec = SceneSpec(
        template="counter",
        params={"from": 0, "to": 1000, "decimals": 0},
        width=640,
        height=360,
        fps=10,
        duration_s=1,
    )
    out = tmp_path / "counter.mp4"
    render_scene(spec, out)
    hashes = _framemd5(out)
    assert hashes[0] != hashes[-1]


@pytest.mark.render
@needs_ffmpeg
def test_three_title_renders_non_blank_webgl_frames(tmp_path, chromium):
    spec = SceneSpec(
        template="three_title",
        params={"text": "VIDEO STUDIO"},
        width=640,
        height=360,
        fps=10,
        duration_s=1,
    )
    out = tmp_path / "three.mp4"
    render_scene(spec, out)
    assert _probe(out)["codec_name"] == "h264"
    raw = subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-i",
            str(out),
            "-vf",
            "select='eq(n,8)'",
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    assert len(raw) == 640 * 360
    lit = sum(1 for value in raw if value > 100)
    assert lit / len(raw) > 0.01, "three_title frame is blank: WebGL did not draw"


@pytest.mark.render
@needs_ffmpeg
def test_transparent_prores_keeps_alpha(tmp_path, chromium):
    spec = SceneSpec(
        html="<body><div style='width:64px;height:64px;background:#f00'></div></body>",
        width=128,
        height=128,
        fps=10,
        duration_s=0.5,
        transparent=True,
    )
    out = tmp_path / "alpha.mov"
    render_scene(spec, out)
    assert "a" in _probe(out)["pix_fmt"]
    rgba = subprocess.run(
        [FFMPEG, "-v", "error", "-i", str(out), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
        capture_output=True,
        check=True,
    ).stdout
    corner_alpha = rgba[3]  # first pixel (top-left), alpha channel
    assert corner_alpha == 0
