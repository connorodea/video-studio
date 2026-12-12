"""Unit tests for `video-studio motion` CLI commands."""

from __future__ import annotations

import json
from pathlib import Path

from video_studio.cli import main
from video_studio.motion.base import MotionResult, MotionSpecError


class _FakeEngine:
    name = "filmstyles"
    summary = "Fake filmstyles engine"
    license = "MIT"

    def __init__(self, *, available: tuple[bool, str] = (True, ""), fail_render: str | None = None):
        self._available = available
        self._fail_render = fail_render
        self.rendered_specs: list[tuple[dict, Path]] = []

    def available(self) -> tuple[bool, str]:
        return self._available

    def templates(self) -> list[dict]:
        return [
            {
                "id": "art-deco",
                "summary": "Gilded Art Deco card",
                "params": {"type": "object", "required": ["template", "title", "lines", "duration_s"]},
            }
        ]

    def validate(self, spec: dict) -> None:
        if spec.get("template") != "art-deco":
            raise MotionSpecError([{"path": "/template", "message": "unknown template"}])

    def render(self, spec: dict, out: Path) -> MotionResult:
        self.validate(spec)
        if self._fail_render:
            raise RuntimeError(self._fail_render)
        self.rendered_specs.append((spec, out))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        return MotionResult(
            path=out,
            duration_s=float(spec.get("duration_s", 3.0)),
            width=1080,
            height=1920,
            fps=30.0,
            meta={"engine": self.name, "template": spec["template"]},
        )


def _patch_registry(monkeypatch, fake: _FakeEngine) -> None:
    monkeypatch.setattr("video_studio.motion.registry.ENGINES", {"filmstyles": "fake:Engine"})

    def _get(name: str):
        if name != "filmstyles":
            raise KeyError(f"unknown motion engine {name!r}")
        return fake

    monkeypatch.setattr("video_studio.motion.registry.get_engine", _get)


def test_motion_engines_json_and_human(monkeypatch, capsys):
    _patch_registry(monkeypatch, _FakeEngine(available=(True, "")))

    assert main(["motion", "engines", "--json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    rows = json.loads(captured.out)
    assert rows == [
        {
            "name": "filmstyles",
            "summary": "Fake filmstyles engine",
            "license": "MIT",
            "available": True,
            "reason": "",
        }
    ]

    assert main(["motion", "engines"]) == 0
    human = capsys.readouterr().out
    assert "filmstyles" in human and "MIT" in human


def test_motion_templates_json_human_and_unknown(monkeypatch, capsys):
    _patch_registry(monkeypatch, _FakeEngine())

    assert main(["motion", "templates", "filmstyles", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1 and rows[0]["id"] == "art-deco"

    assert main(["motion", "templates", "filmstyles"]) == 0
    assert "art-deco" in capsys.readouterr().out

    assert main(["motion", "templates", "missing"]) == 1
    assert "unknown motion engine" in capsys.readouterr().err


def test_motion_validate_valid_invalid_and_missing(monkeypatch, tmp_path, capsys):
    _patch_registry(monkeypatch, _FakeEngine())
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps({"template": "art-deco", "title": "Hi", "lines": ["A"], "duration_s": 3.0}))

    assert main(["motion", "validate", "filmstyles", str(spec_file), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "engine": "filmstyles", "template": "art-deco"}

    assert main(["motion", "validate", "filmstyles", str(spec_file)]) == 0
    assert "ok: valid filmstyles spec" in capsys.readouterr().out

    bad_file = tmp_path / "bad.json"
    bad_file.write_text(json.dumps({"template": "nope", "title": "Hi", "lines": [], "duration_s": 3.0}))
    assert main(["motion", "validate", "filmstyles", str(bad_file), "--json"]) == 1
    err_doc = json.loads(capsys.readouterr().out)
    assert err_doc["ok"] is False and err_doc["errors"][0]["path"] == "/template"

    assert main(["motion", "validate", "filmstyles", str(bad_file)]) == 1
    assert "/template: unknown template" in capsys.readouterr().err

    assert main(["motion", "validate", "filmstyles", str(tmp_path / "missing.json")]) == 1
    assert capsys.readouterr().err


def test_motion_render_json_human_and_error(monkeypatch, tmp_path, capsys):
    fake = _FakeEngine()
    _patch_registry(monkeypatch, fake)
    monkeypatch.setattr(
        "video_studio.cli_motion._ffprobe_summary",
        lambda path: {"codec": "h264", "width": 1080, "height": 1920, "duration_s": 3.0, "size_bytes": 24},
    )

    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps({"template": "art-deco", "title": "Hi", "lines": ["A"], "duration_s": 3.0}))
    out_mp4 = tmp_path / "out.mp4"

    assert main(["motion", "render", "filmstyles", str(spec_file), "-o", str(out_mp4), "--json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    doc = json.loads(captured.out)
    assert doc["engine"] == "filmstyles"
    assert doc["path"] == str(out_mp4)
    assert doc["width"] == 1080 and doc["height"] == 1920
    assert doc["ffprobe"]["codec"] == "h264"
    assert out_mp4.is_file()

    assert main(["motion", "render", "filmstyles", str(spec_file), "-o", str(out_mp4)]) == 0
    assert "1080x1920" in capsys.readouterr().out

    _patch_registry(monkeypatch, _FakeEngine(fail_render="Chromium unavailable"))
    assert main(["motion", "render", "filmstyles", str(spec_file), "-o", str(out_mp4)]) == 1
    assert "Chromium unavailable" in capsys.readouterr().err
