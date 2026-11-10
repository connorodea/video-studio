"""Unit tests for the post-render finisher (DEC-0001: DaVinci Resolve when reachable, FFmpeg otherwise)."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from video_studio import finisher
from video_studio.finisher import (
    FINISHER_FFMPEG,
    FINISHER_OFF,
    FINISHER_RESOLVE,
    finish_render,
    resolve_reachable,
)


def _settings(mode: str = "auto") -> SimpleNamespace:
    return SimpleNamespace(finisher=mode)


def test_finisher_constants() -> None:
    assert FINISHER_RESOLVE == "resolve"
    assert FINISHER_FFMPEG == "ffmpeg"
    assert FINISHER_OFF == "off"


def test_resolve_reachable_via_injected_sys_module(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_mod = types.ModuleType("DaVinciResolveScript")
    fake_mod.scriptapp = lambda name: {"product": "DaVinci Resolve Studio"} if name == "Resolve" else None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "DaVinciResolveScript", fake_mod)

    ok, reason = resolve_reachable()

    assert ok is True
    assert reason == "DaVinci Resolve reachable"


def test_resolve_reachable_returns_false_when_scriptapp_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_mod = types.ModuleType("DaVinciResolveScript")
    fake_mod.scriptapp = lambda _name: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "DaVinciResolveScript", fake_mod)

    ok, reason = resolve_reachable()

    assert ok is False
    assert reason


def test_resolve_reachable_never_raises_when_scriptapp_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_mod = types.ModuleType("DaVinciResolveScript")

    def boom(_name: str) -> object:
        raise RuntimeError("IPC socket closed")

    fake_mod.scriptapp = boom  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "DaVinciResolveScript", fake_mod)

    ok, reason = resolve_reachable()

    assert ok is False
    assert "IPC socket closed" in reason


def test_resolve_reachable_via_resolve_script_api_env_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(sys.modules, "DaVinciResolveScript", raising=False)
    modules_dir = tmp_path / "Scripting" / "Modules"
    modules_dir.mkdir(parents=True)
    (modules_dir / "DaVinciResolveScript.py").write_text(
        "def scriptapp(name):\n    return {'app': name} if name == 'Resolve' else None\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("RESOLVE_SCRIPT_API", str(tmp_path / "Scripting"))
    if hasattr(resolve_reachable, "cache_clear"):
        resolve_reachable.cache_clear()

    ok, reason = resolve_reachable()

    assert ok is True
    assert reason == "DaVinci Resolve reachable"


def test_resolve_reachable_returns_false_when_module_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delitem(sys.modules, "DaVinciResolveScript", raising=False)
    monkeypatch.setenv("RESOLVE_SCRIPT_API", str(tmp_path / "missing-api"))
    monkeypatch.setattr(finisher, "_STANDARD_MODULE_DIRS", (tmp_path / "no-mac", tmp_path / "no-linux"))
    if hasattr(resolve_reachable, "cache_clear"):
        resolve_reachable.cache_clear()

    ok, reason = resolve_reachable()

    assert ok is False
    assert reason


def test_finish_render_off_writes_finisher_json_and_returns_off(tmp_path: Path) -> None:
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    timeline = job_dir / "timeline.json"
    timeline.write_text("{}", encoding="utf-8")
    out_path = job_dir / "output.mp4"

    result = finish_render(_settings("off"), job_dir, timeline, out_path)

    assert result == {"finisher": "off", "finisher_reason": "disabled by VS_FINISHER=off"}
    recorded = json.loads((job_dir / "finisher.json").read_text(encoding="utf-8"))
    assert recorded == result


def test_finish_render_uses_resolve_runner_when_provided(tmp_path: Path) -> None:
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    timeline = job_dir / "timeline.json"
    timeline.write_text("{}", encoding="utf-8")
    out_path = job_dir / "output.mp4"
    out_path.write_bytes(b"ffmpeg-initial-bytes")
    calls: list[tuple[Path, Path, Path]] = []

    def runner(j_dir: Path, tl_file: Path, out: Path) -> None:
        calls.append((j_dir, tl_file, out))
        out.write_bytes(b"resolve-finished-mp4-bytes")

    result = finish_render(_settings("auto"), job_dir, timeline, out_path, resolve_runner=runner)

    assert calls == [(job_dir, timeline, out_path)]
    assert result == {"finisher": "resolve", "finisher_reason": "DaVinci Resolve"}
    assert out_path.read_bytes() == b"resolve-finished-mp4-bytes"
    assert json.loads((job_dir / "finisher.json").read_text(encoding="utf-8")) == result


def test_finish_render_falls_back_to_ffmpeg_when_resolve_unreachable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(finisher, "resolve_reachable", lambda _settings=None: (False, "DaVinci Resolve is not running"))
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    timeline = job_dir / "timeline.json"
    timeline.write_text("{}", encoding="utf-8")
    out_path = job_dir / "output.mp4"
    # Synthetic bytes as written by fast_render in unit tests must not be rejected or re-encoded.
    out_path.write_bytes(b"synthetic-fast-render-mp4")

    result = finish_render(_settings("auto"), job_dir, timeline, out_path)

    assert result["finisher"] == "ffmpeg"
    assert "DaVinci Resolve is not running" in result["finisher_reason"]
    assert out_path.read_bytes() == b"synthetic-fast-render-mp4"
    assert json.loads((job_dir / "finisher.json").read_text(encoding="utf-8")) == result


def test_finish_render_falls_back_to_ffmpeg_when_resolve_runner_raises(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    timeline = job_dir / "timeline.json"
    timeline.write_text("{}", encoding="utf-8")
    out_path = job_dir / "output.mp4"
    out_path.write_bytes(b"ffmpeg-rendered-mp4")

    def failing_runner(_j: Path, _t: Path, out: Path) -> None:
        out.write_bytes(b"")  # even if Resolve clobbers out_path before failing, FFmpeg output is preserved
        raise RuntimeError("Resolve render queue failed")

    with caplog.at_level("WARNING"):
        result = finish_render(_settings("resolve"), job_dir, timeline, out_path, resolve_runner=failing_runner)

    assert result["finisher"] == "ffmpeg"
    assert "Resolve render queue failed" in result["finisher_reason"]
    assert out_path.read_bytes() == b"ffmpeg-rendered-mp4"
    assert any("Resolve" in rec.message for rec in caplog.records)
    assert json.loads((job_dir / "finisher.json").read_text(encoding="utf-8")) == result


def test_finish_render_falls_back_to_ffmpeg_when_resolve_runner_writes_no_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    timeline = job_dir / "timeline.json"
    timeline.write_text("{}", encoding="utf-8")
    out_path = job_dir / "output.mp4"
    out_path.write_bytes(b"ffmpeg-rendered-mp4")

    def noop_runner(_j: Path, _t: Path, _out: Path) -> None:
        return None

    with caplog.at_level("WARNING"):
        result = finish_render(_settings("auto"), job_dir, timeline, out_path, resolve_runner=noop_runner)

    assert result["finisher"] == "ffmpeg"
    assert out_path.read_bytes() == b"ffmpeg-rendered-mp4"
    assert any("Resolve" in rec.message for rec in caplog.records)


def test_finish_render_explicit_ffmpeg_mode_skips_resolve_runner(tmp_path: Path) -> None:
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    timeline = job_dir / "timeline.json"
    timeline.write_text("{}", encoding="utf-8")
    out_path = job_dir / "output.mp4"
    out_path.write_bytes(b"ffmpeg-rendered-mp4")
    called = False

    def runner(_j: Path, _t: Path, _o: Path) -> None:
        nonlocal called
        called = True

    result = finish_render(_settings("ffmpeg"), job_dir, timeline, out_path, resolve_runner=runner)

    assert called is False
    assert result["finisher"] == "ffmpeg"
    assert result["finisher_reason"]
    assert json.loads((job_dir / "finisher.json").read_text(encoding="utf-8")) == result


def test_finish_render_raises_file_not_found_when_ffmpeg_output_missing_or_empty(tmp_path: Path) -> None:
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    timeline = job_dir / "timeline.json"
    timeline.write_text("{}", encoding="utf-8")
    missing_out = job_dir / "missing.mp4"

    with pytest.raises(FileNotFoundError):
        finish_render(_settings("ffmpeg"), job_dir, timeline, missing_out)

    empty_out = job_dir / "empty.mp4"
    empty_out.write_bytes(b"")
    with pytest.raises(FileNotFoundError):
        finish_render(_settings("ffmpeg"), job_dir, timeline, empty_out)


def test_default_resolve_runner_exports_caption_markers_from_real_timeline_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import xml.etree.ElementTree as ET

    from video_studio import resolve_finish
    from video_studio.timeline import Asset, Caption, Provenance, Timeline, VisualClip

    job_dir = tmp_path / "job"
    job_dir.mkdir()
    tl = Timeline(
        width=1080,
        height=1920,
        duration_ms=4000,
        assets=[
            Asset(
                id="visual_00",
                kind="image",
                path="media/frame.png",
                sha256="a" * 64,
                provenance=Provenance(source="procedural", license="generated"),
            )
        ],
        items=[
            VisualClip(asset_id="visual_00", start_ms=0, duration_ms=4000, motion="zoom_in"),
            Caption(text="Solar power surged", start_ms=0, duration_ms=1800),
            Caption(text="Coal stayed flat", start_ms=2000, duration_ms=1800),
        ],
    )
    timeline_file = job_dir / "timeline.json"
    timeline_file.write_text(json.dumps(tl.model_dump(mode="json"), indent=2), encoding="utf-8")
    out_path = job_dir / "output.mp4"
    out_path.write_bytes(b"ffmpeg-source-mp4")

    monkeypatch.setattr(finisher, "resolve_reachable", lambda _settings=None: (True, "DaVinci Resolve reachable"))
    captured_fcpxml: list[str] = []

    def fake_finish_with_resolve(j_dir: Path, fcpxml_path: Path, out: Path, preset: str = "") -> object:
        assert Path(j_dir) == job_dir
        assert preset == "vertical_1080x1920_h264"
        captured_fcpxml.append(Path(fcpxml_path).read_text(encoding="utf-8"))
        Path(out).write_bytes(b"resolve-exported-mp4")
        return SimpleNamespace(output=Path(out))

    monkeypatch.setattr(resolve_finish, "finish_with_resolve", fake_finish_with_resolve)

    result = finish_render(_settings("auto"), job_dir, timeline_file, out_path)

    assert result == {"finisher": "resolve", "finisher_reason": "DaVinci Resolve"}
    assert len(captured_fcpxml) == 1
    root = ET.fromstring(captured_fcpxml[0])  # noqa: S314 - trusted XML generated by _export_timeline_fcpxml
    markers = [node.attrib.get("value") for node in root.iter("marker")]
    assert markers == ["Solar power surged", "Coal stayed flat"]
