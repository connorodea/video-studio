"""Render a SceneSpec to a video file with headless Chromium (UPS-681).

Pipeline: ``capture.mjs`` (Node + Playwright Chromium) steps a virtual clock one frame at a time and writes each
PNG to stdout as ``uint32 big-endian length + PNG``; this module reads the frames and pipes them into ffmpeg.

Determinism: time, ``Math.random``, ``Date`` and timers are virtual (see ``runtime.js``), so a frame depends only
on its index. WebGL runs on SwiftShader, so no GPU is needed.

Sandbox: scenes are loaded with ``setContent`` and every network request is aborted, except data: and blob:.
Vendored libraries are inlined into the document, so the browser never reads a file from disk.
"""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from video_studio.graphics.scene import TEMPLATE_NAMES, SceneSpec

GRAPHICS_DIR = Path(__file__).resolve().parent
TEMPLATE_DIR = GRAPHICS_DIR / "templates"
VENDOR_DIR = GRAPHICS_DIR / "vendor"
CAPTURE_JS = GRAPHICS_DIR / "capture.mjs"
RUNTIME_JS = GRAPHICS_DIR / "runtime.js"
# <repo>/web is where Playwright is declared (web/package.json, @playwright/test). Override with the env var.
PLAYWRIGHT_ENV = "VS_PLAYWRIGHT_MODULE"
DEFAULT_TIMEOUT_S = 300.0
MAX_TIMEOUT_S = 3600.0
MAX_FRAME_BYTES = 64 * 1024 * 1024
_VENDOR_SCRIPT = re.compile(r'<script src="vendor/([A-Za-z0-9._-]+\.js)"></script>')


class GraphicsRenderError(RuntimeError):
    """A render failed: browser, capture, encoder, or the wall-clock limit."""


@dataclass(frozen=True)
class RenderResult:
    path: Path
    frames: int
    width: int
    height: int
    fps: int


def _playwright_entry() -> Path:
    override = os.environ.get(PLAYWRIGHT_ENV)
    if override:
        return Path(override)
    return GRAPHICS_DIR.parents[2] / "web" / "node_modules" / "@playwright" / "test" / "index.mjs"


def _child_env() -> dict[str, str]:
    # Minimal environment: the capture process never sees the parent's secrets.
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "TMPDIR": tempfile.gettempdir(),
        "LANG": "en_US.UTF-8",
    }
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        env["PLAYWRIGHT_BROWSERS_PATH"] = os.environ["PLAYWRIGHT_BROWSERS_PATH"]
    return env


@functools.cache
def browser_status() -> tuple[bool, str]:
    """(True, "") when Chromium launches through Playwright; otherwise (False, reason)."""
    node = shutil.which("node")
    if node is None:
        return False, "node is not on PATH"
    entry = _playwright_entry()
    if not entry.is_file():
        return False, f"Playwright not found at {entry} (run `pnpm install` in web/)"
    try:
        proc = subprocess.run(
            [node, str(CAPTURE_JS), "--probe", str(entry)],
            capture_output=True,
            text=True,
            timeout=180,
            env=_child_env(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, "Chromium probe timed out"
    if proc.returncode != 0:
        return False, (proc.stderr.strip().splitlines() or ["Chromium probe failed"])[-1][:300]
    return True, ""


def _output_format(spec: SceneSpec, out: Path) -> str:
    if spec.transparent:
        # VP9 alpha is not usable with the local ffmpeg libvpx build (alpha is dropped), so only ProRes 4444 is offered.
        if out.suffix != ".mov":
            raise ValueError("transparent output must be .mov (ProRes 4444)")
    elif out.suffix != ".mp4":
        raise ValueError("opaque output must be .mp4 (H.264)")
    return out.suffix


def _ffmpeg_command(ffmpeg: str, spec: SceneSpec, target: Path) -> list[str]:
    head = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "image2pipe",
        "-framerate",
        str(spec.fps),
        "-c:v",
        "png",
        "-i",
        "pipe:0",
    ]
    if spec.transparent:
        codec = ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le"]
    else:
        codec = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    return [*head, *codec, "-r", str(spec.fps), str(target)]


def _inline_vendor(html: str) -> str:
    def replace(match: re.Match[str]) -> str:
        source = VENDOR_DIR / match.group(1)
        if not source.is_file():
            raise GraphicsRenderError(f"vendored library missing: {match.group(1)}")
        # Keep the library from closing the host script element early.
        body = source.read_text(encoding="utf-8").replace("</script", "<\\/script")
        return f"<script>\n{body}\n</script>"

    return _VENDOR_SCRIPT.sub(replace, html)


def _document(spec: SceneSpec) -> str:
    if spec.html is not None:
        return spec.html
    assert spec.template in TEMPLATE_NAMES
    return _inline_vendor((TEMPLATE_DIR / f"{spec.template}.html").read_text(encoding="utf-8"))


def _init_script(spec: SceneSpec) -> str:
    params = json.dumps(spec.params, sort_keys=True)
    return RUNTIME_JS.read_text(encoding="utf-8").replace("__VS_PARAMS__", params)


def _read_exact(stream, size: int) -> bytes:
    chunks = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            raise EOFError("capture process closed its frame stream early")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _drain(stream, sink: list[bytes]) -> threading.Thread:
    thread = threading.Thread(target=lambda: sink.append(stream.read()), daemon=True)
    thread.start()
    return thread


def render_scene(spec: SceneSpec, out_path: Path, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> RenderResult:
    """Render ``spec`` to ``out_path``. Output is written atomically (temp file, then rename)."""
    out = Path(out_path)
    _output_format(spec, out)
    if not 0 < timeout_s <= MAX_TIMEOUT_S:
        raise ValueError(f"timeout_s must be in (0, {MAX_TIMEOUT_S:g}]")
    ok, reason = browser_status()
    if not ok:
        raise GraphicsRenderError(f"Chromium unavailable: {reason}")
    node = shutil.which("node")
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None or node is None:
        raise GraphicsRenderError("ffmpeg and node are required")

    frames = spec.frame_count
    out.parent.mkdir(parents=True, exist_ok=True)
    # Stage next to the output so the final rename stays on one filesystem (the temp dir may be on another disk).
    staging = out.parent / f".{out.name}.partial{out.suffix}"
    work = Path(tempfile.mkdtemp(prefix="vs-graphics-"))
    try:
        config = work / "config.json"
        config.write_text(
            json.dumps(
                {
                    "html": _document(spec),
                    "initScript": _init_script(spec),
                    "width": spec.width,
                    "height": spec.height,
                    "fps": spec.fps,
                    "frames": frames,
                    "transparent": spec.transparent,
                    "timeoutMs": int(timeout_s * 1000),
                    "playwright": str(_playwright_entry()),
                }
            ),
            encoding="utf-8",
        )
        encoder = subprocess.Popen(
            _ffmpeg_command(ffmpeg, spec, staging),
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        capture = subprocess.Popen(
            [node, str(CAPTURE_JS), str(config)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_child_env(),
        )
        capture_err: list[bytes] = []
        encoder_err: list[bytes] = []
        _drain(capture.stderr, capture_err)
        _drain(encoder.stderr, encoder_err)

        timed_out = threading.Event()

        def expire() -> None:
            timed_out.set()
            for proc in (capture, encoder):
                if proc.poll() is None:
                    proc.kill()

        watchdog = threading.Timer(timeout_s, expire)
        watchdog.start()
        try:
            for _ in range(frames):
                (size,) = struct.unpack(">I", _read_exact(capture.stdout, 4))
                if not 0 < size <= MAX_FRAME_BYTES:
                    raise GraphicsRenderError(f"invalid frame size {size}")
                encoder.stdin.write(_read_exact(capture.stdout, size))
            encoder.stdin.close()
            capture.wait()
            encoder.wait()
        except (OSError, EOFError, struct.error) as exc:
            if timed_out.is_set():
                raise GraphicsRenderError(f"render exceeded {timeout_s:g}s wall-clock limit") from exc
            detail = (capture_err or [b""])[0].decode(errors="replace")[-500:]
            raise GraphicsRenderError(f"render failed: {exc}; capture: {detail.strip()}") from exc
        finally:
            watchdog.cancel()
            for proc in (capture, encoder):
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

        if timed_out.is_set():
            raise GraphicsRenderError(f"render exceeded {timeout_s:g}s wall-clock limit")
        if capture.returncode != 0:
            detail = (capture_err or [b""])[0].decode(errors="replace")[-500:]
            raise GraphicsRenderError(f"capture exited {capture.returncode}: {detail.strip()}")
        if encoder.returncode != 0:
            detail = (encoder_err or [b""])[0].decode(errors="replace")[-500:]
            raise GraphicsRenderError(f"ffmpeg exited {encoder.returncode}: {detail.strip()}")

        os.replace(staging, out)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        staging.unlink(missing_ok=True)
    return RenderResult(path=out, frames=frames, width=spec.width, height=spec.height, fps=spec.fps)
