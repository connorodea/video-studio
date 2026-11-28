"""The optional operator browser override must reach both Node launch paths."""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

CAPTURE = Path(__file__).resolve().parents[1] / "src/video_studio/graphics/capture.mjs"


@pytest.mark.parametrize("override", [False, True])
def test_node_launch_paths_use_same_browser_selection(tmp_path, override):
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    executable = str(tmp_path / "browser") if override else None
    module = tmp_path / "playwright.mjs"
    module.write_text(
        "const expected = " + json.dumps(executable) + ";\n"
        """
export const chromium = {async launch(options) {
  const actual = options.executablePath ?? null;
  if (actual !== expected) throw new Error(`unexpected executable: ${actual}`);
  if (!options.headless || !options.args.includes('--host-resolver-rules=MAP * ~NOTFOUND')) {
    throw new Error('launch isolation changed');
  }
  const noop = async () => {};
  const page = {on(){}, setContent: noop, evaluate: noop,
    screenshot: async () => Buffer.from('frame')};
  return {on(){}, close: noop, newContext: async () => ({
    on(){}, setDefaultTimeout(){}, setDefaultNavigationTimeout(){},
    newPage: async () => page, addInitScript: noop, route: noop,
  })};
}};
""",
        encoding="utf-8",
    )
    probe = [node, str(CAPTURE), "--probe", str(module)]
    if executable is not None:
        probe.append(executable)
    assert subprocess.run(probe, check=True, capture_output=True, timeout=20).stdout == b"ok\n"
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "html": "<p>fixture</p>",
                "initScript": "",
                "width": 16,
                "height": 16,
                "fps": 12,
                "frames": 1,
                "transparent": False,
                "timeoutMs": 5000,
                "playwright": str(module),
                "chromiumExecutable": executable,
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run([node, str(CAPTURE), str(config)], check=True, capture_output=True, timeout=20)
    assert result.stdout == struct.pack(">I", 5) + b"frame"


def test_operator_override_validates_absolute_executable(tmp_path, monkeypatch):
    from video_studio.graphics import render as graphics

    monkeypatch.delenv("VS_CHROMIUM_EXECUTABLE", raising=False)
    assert graphics._chromium_executable() is None
    executable = tmp_path / "browser"
    executable.write_text("fixture", encoding="utf-8")
    executable.chmod(0o600)
    for path in ("relative", str(tmp_path), str(executable), str(tmp_path / "missing")):
        monkeypatch.setenv("VS_CHROMIUM_EXECUTABLE", path)
        with pytest.raises(ValueError, match="VS_CHROMIUM_EXECUTABLE"):
            graphics._chromium_executable()
        ok, reason = graphics.browser_status()
        assert not ok and "VS_CHROMIUM_EXECUTABLE" in reason
    executable.chmod(0o700)
    monkeypatch.setenv("VS_CHROMIUM_EXECUTABLE", str(executable))
    assert graphics._chromium_executable() == executable.resolve()


def test_browser_probe_cache_distinguishes_operator_binary(tmp_path, monkeypatch):
    from video_studio.graphics import render as graphics

    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    module = tmp_path / "playwright.mjs"
    module.write_text("// fixture", encoding="utf-8")
    monkeypatch.setenv("VS_PLAYWRIGHT_MODULE", str(module))
    calls = []

    def probe(*args):
        calls.append(args)
        return True, ""

    monkeypatch.setattr(graphics, "_probe_browser", probe)
    for name in ("one", "two"):
        executable = tmp_path / name
        executable.write_text("fixture", encoding="utf-8")
        executable.chmod(0o700)
        monkeypatch.setenv("VS_CHROMIUM_EXECUTABLE", str(executable))
        assert graphics.browser_status() == (True, "")
        assert calls[-1][-2:] == (str(executable.resolve()), executable.stat().st_mtime_ns)
    assert calls[0] != calls[1]
