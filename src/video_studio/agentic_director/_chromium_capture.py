"""Isolated headless Chromium frame-by-frame capture helper (invoked via `proc.run_bounded`).

Communicates with Chromium strictly over `--remote-debugging-pipe` (FD 3 / FD 4, zero open network ports),
loads the self-contained HTML5 Canvas/SVG document via a `data:text/html;base64,...` URL under a
zero-network CSP + Chromium egress blackhole flags, steps `window.__vsRenderFrame(frameIdx)` for every
frame, and writes PNG frames to a local-SSD staging directory.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

_CHROMIUM_SANDBOX_FLAGS: tuple[str, ...] = (
    "--remote-debugging-pipe",
    "--no-sandbox",
    "--disable-gpu",
    "--disable-dev-shm-usage",
    "--font-render-hinting=none",
    "--disable-lcd-text",
    "--hide-scrollbars",
    "--mute-audio",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--disable-features=Translate,MediaRouter,OptimizationHints,WebRtcHideLocalIpsWithMdns",
    # Zero-network egress blackhole (including loopback).
    "--host-resolver-rules=MAP * ~NOTFOUND",
    "--proxy-server=socks5://sandbox.invalid:1",
    "--proxy-bypass-list=<-loopback>",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--enforce-webrtc-ip-handling-policy",
)


class _CdpPipeClient:
    def __init__(self, write_fd: int, read_fd: int, proc: subprocess.Popen[bytes]) -> None:
        self._w = write_fd
        self._r = read_fd
        self._proc = proc
        self._buf = bytearray()
        self._next_id = 1

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout_s: float = 15.0,
    ) -> dict[str, Any]:
        msg_id = self._next_id
        self._next_id += 1
        payload: dict[str, Any] = {"id": msg_id, "method": method}
        if params is not None:
            payload["params"] = params
        if session_id is not None:
            payload["sessionId"] = session_id
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\0"
        view = memoryview(encoded)
        sent = 0
        while sent < len(encoded):
            n = os.write(self._w, view[sent:])
            if n <= 0:
                raise RuntimeError("CDP pipe write failed")
            sent += n

        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            while b"\0" in self._buf:
                idx = self._buf.index(b"\0")
                raw = bytes(self._buf[:idx])
                del self._buf[: idx + 1]
                if not raw:
                    continue
                msg = json.loads(raw.decode("utf-8", errors="replace"))
                if msg.get("id") == msg_id:
                    if "error" in msg:
                        raise RuntimeError(f"CDP {method} error: {msg['error']}")
                    return msg
            remaining = max(0.02, deadline - time.monotonic())
            ready, _, _ = select.select([self._r], [], [], remaining)
            if not ready:
                if self._proc.poll() is not None:
                    break
                continue
            chunk = os.read(self._r, 65536)
            if not chunk:
                break
            self._buf.extend(chunk)
        stderr_tail = ""
        if self._proc.stderr is not None and self._proc.poll() is not None:
            with contextlib.suppress(OSError, ValueError):
                stderr_tail = self._proc.stderr.read().decode("utf-8", errors="replace")[-400:]
        raise TimeoutError(f"CDP {method} timed out after {timeout_s:.1f}s {stderr_tail}".strip())


def capture_frames(cfg: dict[str, Any]) -> int:
    executable = str(cfg["executable"])
    html_path = Path(cfg["html_path"])
    frames_dir = Path(cfg["frames_dir"])
    user_data_dir = Path(cfg["user_data_dir"])
    width = int(cfg["width"])
    height = int(cfg["height"])
    total_frames = max(1, int(cfg["total_frames"]))
    timeout_s = max(10.0, float(cfg.get("timeout_s", 120.0)))
    is_headless_shell = bool(cfg.get("is_headless_shell", False))

    frames_dir.mkdir(parents=True, exist_ok=True)
    user_data_dir.mkdir(parents=True, exist_ok=True)
    html_bytes = html_path.read_bytes()
    data_url = "data:text/html;base64," + base64.b64encode(html_bytes).decode("ascii")

    argv = [executable]
    if not is_headless_shell:
        argv.append("--headless=new")
    argv.extend(_CHROMIUM_SANDBOX_FLAGS)
    argv.append(f"--user-data-dir={user_data_dir}")
    argv.append("about:blank")

    r_in0, w_in = os.pipe()
    r_out, w_out0 = os.pipe()
    # Keep the child's pipe ends above FD 4 so the shell redirect below cannot clobber them.
    r_in = fcntl.fcntl(r_in0, fcntl.F_DUPFD, 10)
    w_out = fcntl.fcntl(w_out0, fcntl.F_DUPFD, 10)
    os.close(r_in0)
    os.close(w_out0)
    # Chromium's --remote-debugging-pipe reads FD 3 and writes FD 4. A shell redirect places them there,
    # so no pre-exec hook is needed; start_new_session replaces setsid().
    wrapped = ["/bin/sh", "-c", f'exec "$@" 3<&{r_in} 4>&{w_out} {r_in}<&- {w_out}>&-', "sh", *argv]
    proc = subprocess.Popen(
        wrapped,
        pass_fds=(r_in, w_out),
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    os.close(r_in)
    os.close(w_out)

    deadline = time.monotonic() + timeout_s
    try:
        cdp = _CdpPipeClient(w_in, r_out, proc)
        per_step_timeout = min(20.0, max(5.0, timeout_s / 3.0))

        created = cdp.call(
            "Target.createTarget",
            {"url": "about:blank", "width": width, "height": height},
            timeout_s=per_step_timeout,
        )
        target_id = created["result"]["targetId"]
        attached = cdp.call(
            "Target.attachToTarget",
            {"targetId": target_id, "flatten": True},
            timeout_s=per_step_timeout,
        )
        sid = attached["result"]["sessionId"]

        cdp.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
            session_id=sid,
            timeout_s=per_step_timeout,
        )
        cdp.call("Page.enable", session_id=sid, timeout_s=per_step_timeout)
        with contextlib.suppress(RuntimeError):
            cdp.call("Network.enable", session_id=sid, timeout_s=5.0)
            cdp.call(
                "Network.setBlockedURLs",
                {"urls": ["http://*", "https://*", "ws://*", "wss://*", "file://*"]},
                session_id=sid,
                timeout_s=5.0,
            )

        cdp.call("Page.navigate", {"url": data_url}, session_id=sid, timeout_s=per_step_timeout)

        # Wait until our sandboxed runtime registers `window.__vsRenderFrame`
        ready_deadline = min(deadline, time.monotonic() + 10.0)
        while time.monotonic() < ready_deadline:
            ev = cdp.call(
                "Runtime.evaluate",
                {"expression": "typeof window.__vsRenderFrame === 'function'", "returnByValue": True},
                session_id=sid,
                timeout_s=5.0,
            )
            if ev.get("result", {}).get("result", {}).get("value") is True:
                break
            time.sleep(0.02)
        else:
            raise RuntimeError("Sandboxed scene HTML failed to register window.__vsRenderFrame")

        # Wait for document fonts if available
        with contextlib.suppress(RuntimeError, TimeoutError):
            cdp.call(
                "Runtime.evaluate",
                {"expression": "document.fonts ? document.fonts.ready.then(() => true) : true", "awaitPromise": True},
                session_id=sid,
                timeout_s=5.0,
            )

        for frame_idx in range(total_frames):
            rem = deadline - time.monotonic()
            if rem <= 0.5:
                raise TimeoutError(f"Chromium frame capture exceeded {timeout_s:.1f}s limit at frame {frame_idx}")
            ev = cdp.call(
                "Runtime.evaluate",
                {
                    "expression": f"window.__vsRenderFrame({frame_idx})",
                    "awaitPromise": True,
                },
                session_id=sid,
                timeout_s=min(15.0, rem),
            )
            exc = ev.get("result", {}).get("exceptionDetails")
            if exc:
                desc = (exc.get("exception") or {}).get("description") or exc.get("text") or str(exc)
                raise RuntimeError(f"Scene JS error at frame {frame_idx}: {desc[:400]}")

            shot = cdp.call(
                "Page.captureScreenshot",
                {"format": "png", "fromSurface": True},
                session_id=sid,
                timeout_s=min(15.0, rem),
            )
            png_bytes = base64.b64decode(shot["result"]["data"])
            (frames_dir / f"frame_{frame_idx:06d}.png").write_bytes(png_bytes)

        return total_frames
    finally:
        with contextlib.suppress(OSError):
            os.close(w_in)
        with contextlib.suppress(OSError):
            os.close(r_out)
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(OSError):
            proc.kill()
        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
            proc.wait(timeout=3.0)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        sys.stderr.write("usage: _chromium_capture.py <config.json>\n")
        return 2
    try:
        cfg = json.loads(Path(args[0]).read_text(encoding="utf-8"))
        count = capture_frames(cfg)
        sys.stdout.write(json.dumps({"captured_frames": count}) + "\n")
        return 0
    except Exception as exc:
        sys.stderr.write(f"chromium_capture_error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
