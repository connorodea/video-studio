"""Render a SceneSpec to a video file with headless Chromium (UPS-681).

Pipeline: ``capture.mjs`` (Node + Playwright Chromium) steps a virtual clock one frame at a time and writes each
PNG to stdout as ``uint32 big-endian length + PNG``; this module reads the frames and pipes them into ffmpeg.

Determinism: time, ``Math.random``, ``Date``, timers and CSS/Web Animations are virtual (see ``runtime.js``), so a
frame depends only on its index. WebGL runs on SwiftShader, so no GPU is needed.

Sandbox: scenes are loaded with ``setContent`` under a strict Content-Security-Policy, Chromium's DNS/proxy/WebRTC
stack is blackholed (including loopback), Playwright aborts all non-``data:`` requests and WebSockets, and worker /
socket / beacon / WebRTC constructors are locked down in ``runtime.js``. Vendored libraries are inlined into the
document, so the browser never reads a file from disk.
"""

from __future__ import annotations

import contextlib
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
MAX_STDERR_BYTES = 32 * 1024
_VENDOR_SCRIPT = re.compile(r'<script src="vendor/([A-Za-z0-9._-]+\.js)"></script>')
_SANDBOX_CSP = (
    '<meta http-equiv="Content-Security-Policy" content="'
    "connect-src 'none'; worker-src 'none'; child-src 'none'; "
    "frame-src 'none'; object-src 'none'; form-action 'none'\">"
)
_DOC_PREAMBLE = re.compile(
    r"^(?:\s|<!--[\s\S]*?-->)*"
    r"(?:<!doctype[^>]*>(?:\s|<!--[\s\S]*?-->)*)?"
    r"(?:<html\b[^>]*>(?:\s|<!--[\s\S]*?-->)*)?"
    r"(?P<head><head\b[^>]*>)?",
    re.IGNORECASE,
)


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


def _browsers_path() -> str:
    explicit = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")
    if explicit:
        return explicit
    real_home = os.environ.get("HOME", "")
    if real_home:
        for candidate in (
            Path(real_home) / "Library" / "Caches" / "ms-playwright",
            Path(os.environ.get("XDG_CACHE_HOME") or (Path(real_home) / ".cache")) / "ms-playwright",
        ):
            if candidate.is_dir():
                return str(candidate)
    return ""


def _child_env(home_dir: Path | None = None) -> dict[str, str]:
    # Minimal environment: the capture process never sees the parent's secrets or real $HOME.
    safe_home = str(home_dir) if home_dir is not None else tempfile.gettempdir()
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": safe_home,
        "TMPDIR": tempfile.gettempdir(),
        "LANG": "en_US.UTF-8",
    }
    browsers = _browsers_path()
    if browsers:
        env["PLAYWRIGHT_BROWSERS_PATH"] = browsers
    return env


@functools.lru_cache(maxsize=8)
def _probe_browser(node: str, entry_str: str, entry_mtime_ns: int, browsers_path: str) -> tuple[bool, str]:
    del entry_mtime_ns  # part of the cache key so updated modules re-probe
    probe_home = Path(tempfile.mkdtemp(prefix="vs-gfx-probe-"))
    try:
        env = _child_env(probe_home)
        if browsers_path:
            env["PLAYWRIGHT_BROWSERS_PATH"] = browsers_path
        proc = subprocess.run(
            [node, str(CAPTURE_JS), "--probe", entry_str],
            capture_output=True,
            text=True,
            timeout=20,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, "Chromium probe timed out"
    finally:
        shutil.rmtree(probe_home, ignore_errors=True)
    if proc.returncode != 0:
        lines = proc.stderr.strip().splitlines()
        return False, (lines[-1] if lines else "Chromium probe failed")[:300]
    return True, ""


def browser_status() -> tuple[bool, str]:
    """(True, "") when Chromium launches and renders a probe page; otherwise (False, reason)."""
    node = shutil.which("node")
    if node is None:
        return False, "node is not on PATH"
    entry = _playwright_entry()
    if not entry.is_file():
        return False, f"Playwright not found at {entry} (run `pnpm install` in web/)"
    resolved = entry.resolve()
    return _probe_browser(node, str(resolved), resolved.stat().st_mtime_ns, _browsers_path())


browser_status.cache_clear = _probe_browser.cache_clear  # type: ignore[attr-defined]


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


def _inject_sandbox_csp(html: str) -> str:
    match = _DOC_PREAMBLE.match(html)
    assert match is not None
    pos = match.end()
    if match.group("head"):
        return f"{html[:pos]}{_SANDBOX_CSP}{html[pos:]}"
    return f"{html[:pos]}<head>{_SANDBOX_CSP}</head>{html[pos:]}"


def _document(spec: SceneSpec) -> str:
    if spec.html is not None:
        raw = spec.html
    else:
        assert spec.template in TEMPLATE_NAMES
        raw = _inline_vendor((TEMPLATE_DIR / f"{spec.template}.html").read_text(encoding="utf-8"))
    return _inject_sandbox_csp(raw)


def _init_script(spec: SceneSpec) -> str:
    params = json.dumps(spec.params, sort_keys=True)
    transparent = "true" if spec.transparent else "false"
    return (
        RUNTIME_JS.read_text(encoding="utf-8")
        .replace("__VS_PARAMS__", params)
        .replace("__VS_TRANSPARENT__", transparent)
    )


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


def _drain(stream, sink: list[bytes], *, max_bytes: int = MAX_STDERR_BYTES) -> threading.Thread:
    def reader() -> None:
        tail = bytearray()
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    break
                tail.extend(chunk)
                if len(tail) > max_bytes:
                    del tail[:-max_bytes]
        except (OSError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError, ValueError):
                stream.close()
            sink.append(bytes(tail))

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    return thread


def render_scene(spec: SceneSpec, out_path: Path, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> RenderResult:
    """Render ``spec`` to ``out_path``. Output is written atomically (unique temp file, then rename)."""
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
    # Unique per-invocation staging file next to output so concurrent renders never collide and rename stays atomic.
    fd, staging_raw = tempfile.mkstemp(prefix=f".{out.stem}.", suffix=f".partial{out.suffix}", dir=out.parent)
    os.close(fd)
    staging = Path(staging_raw)
    work = Path(tempfile.mkdtemp(prefix="vs-graphics-"))
    try:
        child_home = work / "home"
        child_home.mkdir()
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
            env=_child_env(child_home),
        )
        capture_err: list[bytes] = []
        encoder_err: list[bytes] = []
        capture_drain = _drain(capture.stderr, capture_err)
        encoder_drain = _drain(encoder.stderr, encoder_err)

        timed_out = threading.Event()

        def expire() -> None:
            timed_out.set()
            for proc in (capture, encoder):
                if proc.poll() is None:
                    proc.kill()

        watchdog = threading.Timer(timeout_s, expire)
        watchdog.start()
        stream_exc: Exception | None = None
        frame_err: GraphicsRenderError | None = None
        try:
            assert capture.stdout is not None and encoder.stdin is not None
            for _ in range(frames):
                (size,) = struct.unpack(">I", _read_exact(capture.stdout, 4))
                if not 0 < size <= MAX_FRAME_BYTES:
                    frame_err = GraphicsRenderError(f"invalid frame size {size}")
                    break
                encoder.stdin.write(_read_exact(capture.stdout, size))
            if frame_err is None:
                encoder.stdin.close()
                capture.wait()
                encoder.wait()
        except (OSError, EOFError, struct.error) as exc:
            stream_exc = exc
        finally:
            watchdog.cancel()
            for proc in (capture, encoder):
                if proc.poll() is None:
                    proc.kill()
            if encoder.stdin is not None:
                with contextlib.suppress(BrokenPipeError, OSError, ValueError):
                    encoder.stdin.close()
            if capture.stdout is not None:
                with contextlib.suppress(OSError, ValueError):
                    capture.stdout.close()
            capture.wait()
            encoder.wait()
            capture_drain.join(timeout=2.0)
            encoder_drain.join(timeout=2.0)

        if frame_err is not None:
            raise frame_err
        if timed_out.is_set() or capture.returncode == 3:
            raise GraphicsRenderError(f"render exceeded {timeout_s:g}s wall-clock limit") from stream_exc
        if capture.returncode != 0:
            detail = b"".join(capture_err).decode(errors="replace")[-500:].strip()
            raise GraphicsRenderError(f"capture exited {capture.returncode}: {detail}") from stream_exc
        if stream_exc is not None:
            detail = b"".join(capture_err).decode(errors="replace")[-500:].strip()
            raise GraphicsRenderError(f"render failed: {stream_exc}; capture: {detail}") from stream_exc
        if encoder.returncode != 0:
            detail = b"".join(encoder_err).decode(errors="replace")[-500:].strip()
            raise GraphicsRenderError(f"ffmpeg exited {encoder.returncode}: {detail}")

        os.replace(staging, out)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        staging.unlink(missing_ok=True)
    return RenderResult(path=out, frames=frames, width=spec.width, height=spec.height, fps=spec.fps)
