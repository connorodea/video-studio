"""Tests for the Manim motion engine, safe expression parser, and `video-studio motion` CLI."""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path

import httpx
import pytest

from video_studio.cli import main
from video_studio.client import Client, ClientConfig
from video_studio.motion import ENGINES, get_engine
from video_studio.motion.base import MotionResult, MotionSpecError
from video_studio.motion.engines import manim as manim_mod
from video_studio.motion.engines.manim import (
    Engine,
    SafeExpressionError,
    parse_safe_expression,
    validate_safe_latex,
)

# ---------- registry & metadata ----------


def test_registry_registers_manim_lazily():
    assert ENGINES["manim"] == "video_studio.motion.engines.manim:Engine"
    engine = get_engine("manim")
    assert isinstance(engine, Engine)
    assert engine.name == "manim"
    assert engine.license == "MIT"
    assert "3Blue1Brown" in engine.summary

    with pytest.raises(KeyError, match="unknown motion engine"):
        get_engine("does-not-exist")


def test_templates_catalog_lists_all_six_templates_with_schemas():
    engine = Engine()
    templates = engine.templates()
    ids = [t["id"] for t in templates]
    assert ids == [
        "equation_reveal",
        "graph_plot",
        "number_line",
        "bar_race",
        "vector_transform",
        "title_card",
    ]
    for tpl in templates:
        assert tpl["summary"]
        schema = tpl["params"]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert "resolution" in schema["properties"]


# ---------- availability checks ----------


def test_available_reports_missing_manim_and_install_hint(monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if name in ("manim", "sympy") else object())
    monkeypatch.setattr(manim_mod, "_check_cairo_importable", lambda: True)
    monkeypatch.setattr(manim_mod.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    ok, reason = Engine().available()
    assert ok is False
    assert "uv sync --extra manim" in reason


def test_available_reports_missing_cairo_and_latex(monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(manim_mod, "_check_cairo_importable", lambda: False)
    monkeypatch.setattr(manim_mod.shutil, "which", lambda cmd: "/usr/bin/ffmpeg" if cmd == "ffmpeg" else None)
    ok, reason = Engine().available()
    assert ok is False
    assert "cairo" in reason.lower()
    assert "latex" in reason.lower()
    assert "dvisvgm" in reason.lower()


def test_available_returns_true_when_all_dependencies_present(monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(manim_mod, "_check_cairo_importable", lambda: True)
    monkeypatch.setattr(manim_mod.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    ok, reason = Engine().available()
    assert (ok, reason) == (True, "")


# ---------- safe expression parser & injection defense ----------


@pytest.mark.parametrize(
    ("expr", "x", "expected"),
    [
        ("x^2 - 2*x + 1", 3.0, 4.0),
        ("sin(x) * exp(-0.2 * x)", 0.0, 0.0),
        ("cos(pi * x) + abs(-2)", 1.0, 1.0),
        ("sqrt(x) + cbrt(8)", 9.0, 5.0),
        ("log10(100) + log2(8) + ln(e)", 1.0, 6.0),
        ("log(8, 2) + floor(2.9) + ceil(1.1)", 0.0, 7.0),
        ("tau / pi", 0.0, 2.0),
    ],
)
def test_safe_expression_evaluates_valid_math(expr, x, expected):
    parsed = parse_safe_expression(expr)
    assert math.isclose(parsed.evaluate(x), expected, rel_tol=1e-6, abs_tol=1e-6)
    if importlib.util.find_spec("sympy") is not None:
        sym = parsed.to_sympy()
        assert sym is not None
        assert isinstance(parsed.to_latex(), str)


@pytest.mark.parametrize(
    "payload",
    [
        "__import__('os').system('id')",
        '__import__("subprocess").check_output(["id"])',
        "open('/etc/passwd').read()",
        "eval('1+1')",
        "exec('import os')",
        "(lambda x: x)(1)",
        "().__class__.__base__.__subclasses__()",
        "x.__class__",
        "[x for x in range(5)]",
        "sin(x); import os",
        "getattr(x, 'real')",
        "globals()",
        "locals()",
        "__builtins__",
        "9**9**9",
        "x**100000",
        "sin(x, bad=1)",
        "'string'",
        "True + x",
        "y + 1",
        "system(x)",
        "sin",
        "",
        "   ",
        "x + " * 80 + "1",
    ],
)
def test_safe_expression_rejects_code_injection_and_dos(payload):
    with pytest.raises(SafeExpressionError):
        parse_safe_expression(payload)

    engine = Engine()
    with pytest.raises(MotionSpecError) as exc_info:
        engine.validate({"template": "graph_plot", "params": {"expression": payload}})
    assert any(err["path"] == "/params/expression" for err in exc_info.value.errors)


@pytest.mark.parametrize(
    "payload",
    [
        r"\write18{id}",
        r"\immediate\write18{rm -rf /}",
        r"\input{/etc/passwd}",
        r"\include{secret}",
        r"\catcode`\@=11",
        r"\def\evil{boom}",
        r"\usepackage{shellesc}",
        r"\directlua{os.execute('id')}",
        r"\openin1=/etc/passwd",
        r"a^{2",
        r"a^2}",
        "",
    ],
)
def test_equation_reveal_rejects_tex_injection(payload):
    assert validate_safe_latex(payload) is not None
    with pytest.raises(MotionSpecError) as exc_info:
        Engine().validate({"template": "equation_reveal", "params": {"steps": [payload]}})
    assert any(err["path"] == "/params/steps/0" for err in exc_info.value.errors)


# ---------- template validation ----------


@pytest.mark.parametrize(
    "spec",
    [
        {
            "template": "equation_reveal",
            "resolution": "1080x1920",
            "params": {
                "title": "Pythagorean Theorem",
                "steps": ["a^2 + b^2 = c^2", r"c = \sqrt{a^2 + b^2}"],
                "highlight_index": 1,
            },
        },
        {
            "template": "graph_plot",
            "resolution": "1920x1080",
            "params": {
                "title": "Damped Sine",
                "expression": "sin(2*x) * exp(-0.15*x)",
                "x_range": [-4, 4, 1],
                "y_range": [-2, 2, 1],
                "show_area": True,
            },
        },
        {
            "template": "number_line",
            "params": {
                "title": "Adding Integers",
                "min_value": -5,
                "max_value": 5,
                "step": 1,
                "points": [{"value": -2, "label": "start"}, {"value": 3, "label": "end"}],
                "jumps": [{"from": -2, "to": 3, "label": "+5"}],
                "highlight_range": [-2, 3],
            },
        },
        {
            "template": "bar_race",
            "params": {
                "title": "Monthly Output",
                "unit": "k",
                "frames": [
                    {"label": "Jan", "bars": [{"name": "Alpha", "value": 10}, {"name": "Beta", "value": 15}]},
                    {"label": "Feb", "bars": [{"name": "Alpha", "value": 24}, {"name": "Beta", "value": 18}]},
                ],
                "top_n": 2,
            },
        },
        {
            "template": "vector_transform",
            "params": {
                "title": "Shear Matrix",
                "matrix": [[1, 1], [0, 1]],
                "vectors": [{"coords": [1, 2], "label": "v", "color": "#FACC15"}],
                "show_basis": True,
                "show_determinant": True,
            },
        },
        {
            "template": "title_card",
            "params": {
                "kicker": "Episode 01",
                "title": "Fourier Transforms",
                "subtitle": "Seeing waves in frequency space",
                "duration_s": 3.0,
            },
        },
    ],
)
def test_validate_accepts_all_six_valid_templates(spec):
    Engine().validate(spec)


def test_validate_rejects_invalid_fields_with_json_pointers():
    engine = Engine()

    with pytest.raises(MotionSpecError) as exc:
        engine.validate({"template": "unknown"})
    assert exc.value.errors[0]["path"] == "/template"

    with pytest.raises(MotionSpecError) as exc:
        engine.validate({"template": "title_card", "params": {"title": "Hi", "resolution": "640x480"}})
    assert any(e["path"] == "/params/resolution" for e in exc.value.errors)

    with pytest.raises(MotionSpecError) as exc:
        engine.validate({"template": "vector_transform", "params": {"matrix": [[1, 2, 3], [4, 5, 6]]}})
    assert any(e["path"] == "/params/matrix" for e in exc.value.errors)

    with pytest.raises(MotionSpecError) as exc:
        engine.validate(
            {
                "template": "number_line",
                "params": {"min_value": 0, "max_value": 5, "points": [{"value": 9}]},
            }
        )
    assert any(e["path"] == "/params/points/0/value" for e in exc.value.errors)

    with pytest.raises(MotionSpecError) as exc:
        engine.validate(
            {
                "template": "bar_race",
                "params": {
                    "frames": [{"label": "Q1", "bars": [{"name": "A", "value": -5}]}],
                },
            }
        )
    assert any(e["path"] == "/params/frames/0/bars/0/value" for e in exc.value.errors)


# ---------- CLI tests (local & remote HTTP) ----------


def test_cli_motion_local_commands(tmp_path, monkeypatch, capsys):
    # engines --json
    assert main(["motion", "engines", "--json"]) == 0
    engines = json.loads(capsys.readouterr().out)
    assert any(row["name"] == "manim" and row["license"] == "MIT" for row in engines)

    # templates --json
    assert main(["motion", "templates", "manim", "--json"]) == 0
    templates = json.loads(capsys.readouterr().out)
    assert len(templates) == 6
    assert {t["id"] for t in templates} == {
        "equation_reveal",
        "graph_plot",
        "number_line",
        "bar_race",
        "vector_transform",
        "title_card",
    }

    # validate valid spec
    spec_path = tmp_path / "good.json"
    spec_path.write_text(json.dumps({"template": "title_card", "params": {"title": "Hello"}}))
    assert main(["motion", "validate", "manim", str(spec_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "engine": "manim", "errors": []}

    # validate injection spec -> exit 1
    bad_path = tmp_path / "bad.json"
    bad_path.write_text(
        json.dumps({"template": "graph_plot", "params": {"expression": "__import__('os').system('x')"}})
    )
    assert main(["motion", "validate", "manim", str(bad_path), "--json"]) == 1
    bad_out = json.loads(capsys.readouterr().out)
    assert bad_out["ok"] is False
    assert bad_out["errors"][0]["path"] == "/params/expression"

    # unknown engine -> exit 1
    assert main(["motion", "templates", "nope", "--json"]) == 1
    assert "unknown motion engine" in capsys.readouterr().err

    # local render mocked -> ffprobe summary JSON
    out_mp4 = tmp_path / "out.mp4"

    def fake_render(self, spec, out: Path) -> MotionResult:
        out.write_bytes(b"fake-mp4")
        return MotionResult(
            path=out,
            duration_s=3.0,
            width=1080,
            height=1920,
            fps=30.0,
            meta={"engine": "manim", "template": "title_card", "ffprobe": {"width": 1080, "height": 1920}},
        )

    monkeypatch.setattr(Engine, "render", fake_render)
    assert main(["motion", "render", "manim", str(spec_path), "-o", str(out_mp4), "--json"]) == 0
    rendered = json.loads(capsys.readouterr().out)
    assert rendered["engine"] == "manim"
    assert rendered["width"] == 1080
    assert rendered["height"] == 1920
    assert rendered["duration_s"] == 3.0
    assert rendered["ffprobe"] == {"width": 1080, "height": 1920}


def test_cli_motion_remote_commands_call_http_client(tmp_path, monkeypatch, capsys):
    calls: list[httpx.Request] = []

    def reply(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/v1/motion/engines":
            return httpx.Response(200, json=[{"name": "manim", "license": "MIT", "available": True, "reason": ""}])
        if request.url.path == "/v1/motion/engines/manim/templates":
            return httpx.Response(200, json=[{"id": "title_card", "summary": "Title", "params": {}}])
        if request.url.path == "/v1/motion/validate":
            return httpx.Response(200, json={"ok": True, "errors": []})
        if request.url.path == "/v1/motion/renders":
            return httpx.Response(202, json={"id": "job-123", "status": "queued"})
        return httpx.Response(404, json={"detail": "not found"})

    cfg = ClientConfig("https://studio.example", "test-key")
    spec_path = tmp_path / "spec.json"
    spec_body = {"template": "title_card", "params": {"title": "Remote Card"}}
    spec_path.write_text(json.dumps(spec_body))

    with httpx.Client(base_url=cfg.url, transport=httpx.MockTransport(reply)) as http:
        monkeypatch.setattr("video_studio.cli._client", lambda: Client(cfg, http=http))

        assert main(["motion", "engines", "--remote", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)[0]["name"] == "manim"

        assert main(["motion", "templates", "manim", "--remote", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)[0]["id"] == "title_card"

        assert main(["motion", "validate", "manim", str(spec_path), "--remote", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["ok"] is True

        assert main(["motion", "render", "manim", str(spec_path), "--remote", "--idempotency-key", "k1", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["id"] == "job-123"
        assert calls[-1].headers["idempotency-key"] == "k1"

        assert main(["motion", "templates", "missing", "--remote", "--json"]) == 1
        assert "not found" in capsys.readouterr().err

    assert [(r.method, r.url.path) for r in calls[:4]] == [
        ("GET", "/v1/motion/engines"),
        ("GET", "/v1/motion/engines/manim/templates"),
        ("POST", "/v1/motion/validate"),
        ("POST", "/v1/motion/renders"),
    ]


# ---------- optional real headless render test ----------


def test_real_manim_render_if_installed(tmp_path):
    engine = Engine()
    ok, reason = engine.available()
    if not ok:
        pytest.skip(f"manim engine not available: {reason}")

    out_mp4 = tmp_path / "graph_vertical.mp4"
    spec = {
        "template": "graph_plot",
        "resolution": "1080x1920",
        "fps": 24,
        "params": {
            "title": "Sine Wave",
            "expression": "sin(x)",
            "x_range": [-3, 3, 1],
            "y_range": [-2, 2, 1],
            "duration_s": 2.0,
        },
    }
    result = engine.render(spec, out_mp4)
    assert result.path == out_mp4
    assert out_mp4.is_file() and out_mp4.stat().st_size > 1000
    assert result.width == 1080
    assert result.height == 1920
    assert result.duration_s > 0.5
    assert result.fps > 0
    assert result.meta["template"] == "graph_plot"
