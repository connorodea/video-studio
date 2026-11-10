"""Unit tests for automatic numeric-comparison chart insertion (src/video_studio/director/charts.py)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from video_studio.director import charts
from video_studio.director.charts import extract_numeric_comparison, maybe_insert_chart_shot
from video_studio.director.llm import ReplayChat
from video_studio.graphics import chart_agent
from video_studio.graphics import render as graphics_render
from video_studio.graphics.render import GraphicsRenderError, RenderResult


def _settings(chart_insert: str = "auto") -> SimpleNamespace:
    return SimpleNamespace(chart_insert=chart_insert, openrouter_model="anthropic/claude-haiku-4.5")


def _assert_strict_script_provenance(source_text: str, points: list[chart_agent.DataPoint]) -> None:
    allowed = chart_agent._tokens(source_text)
    assert 2 <= len(points) <= 6
    labels = [p.label.strip() for p in points]
    assert all(1 <= len(lbl) <= 40 for lbl in labels)
    assert len(set(labels)) == len(labels)
    for point in points:
        assert point.value >= 0
        assert point.value.is_integer()
        assert point.value in allowed, f"value {point.value} not verbatim in {source_text!r}"
        assert chart_agent._tokens(point.label) <= allowed, (
            f"label {point.label!r} uses numbers outside {source_text!r}"
        )


@pytest.mark.parametrize(
    ("sentences", "expected_values", "expected_idx"),
    [
        (
            ["Solar grew 45 percent while coal dropped to 18 percent."],
            [45.0, 18.0],
            0,
        ),
        (
            ["Plan A costs $120 vs Plan B at $45."],
            [120.0, 45.0],
            0,
        ),
        (
            ["In 2020 sales hit 1200 and in 2024 sales reached 3400."],
            [1200.0, 3400.0],
            0,
        ),
        (
            [
                "Clean power is reshaping the grid.",
                "Solar installations reached 450 gigawatts while new coal stayed at 120 gigawatts.",
                "Storage keeps climbing too.",
            ],
            [450.0, 120.0],
            1,
        ),
        (
            ["Electric cars sold 1,200 units compared to hybrids at 950 units."],
            [1200.0, 950.0],
            0,
        ),
        (
            ["Python scored 85 points, Rust scored 92 points, and Go scored 78 points."],
            [85.0, 92.0, 78.0],
            0,
        ),
    ],
)
def test_extract_numeric_comparison_positive_cases(
    sentences: list[str], expected_values: list[float], expected_idx: int
) -> None:
    found = extract_numeric_comparison(sentences)

    assert found is not None
    request, points, sentence_index = found
    assert request.strip()
    assert sentence_index == expected_idx
    assert [p.value for p in points] == expected_values
    _assert_strict_script_provenance(" ".join(sentences), points)


def test_extract_numeric_comparison_across_adjacent_sentences() -> None:
    sentences = [
        "Grid additions shifted dramatically last year.",
        "Solar capacity jumped to 450 gigawatts.",
        "Meanwhile, coal capacity fell to 120 gigawatts.",
    ]
    found = extract_numeric_comparison(sentences)

    assert found is not None
    _request, points, sentence_index = found
    assert sentence_index == 1
    assert [p.value for p in points] == [450.0, 120.0]
    _assert_strict_script_provenance(" ".join(sentences[1:3]), points)


@pytest.mark.parametrize(
    "sentences",
    [
        [],
        ["Octopuses have three hearts and blue blood.", "They solve puzzles quickly."],
        ["The rocket climbed 45 miles into the upper atmosphere."],
        ["In 2020 and 2021 we walked through the quiet neighborhood."],
        ["Between 1995 and 2005 the harbor was rebuilt."],
        ["Drug A lowered risk by 17.3 percent while Drug B lowered it by 8.4 percent."],
        ["Chapter 1 and Chapter 2 introduce the core concepts."],
    ],
)
def test_extract_numeric_comparison_rejects_non_comparisons_and_never_rounds(sentences: list[str]) -> None:
    assert extract_numeric_comparison(sentences) is None


def test_maybe_insert_chart_shot_respects_off_switch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden_probe() -> tuple[bool, str]:
        raise AssertionError("browser_status should not run when chart_insert=off")

    monkeypatch.setattr(graphics_render, "browser_status", forbidden_probe)
    result = maybe_insert_chart_shot(
        ["Solar grew 45 percent while coal dropped to 18 percent."],
        tmp_path,
        _settings("off"),
    )
    assert result is None


def test_maybe_insert_chart_shot_returns_none_for_non_comparison_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden_probe() -> tuple[bool, str]:
        raise AssertionError("browser_status should not run when script has no comparison")

    monkeypatch.setattr(graphics_render, "browser_status", forbidden_probe)
    result = maybe_insert_chart_shot(
        ["Octopuses camouflage themselves in milliseconds."],
        tmp_path,
        _settings("auto"),
    )
    assert result is None


def test_maybe_insert_chart_shot_skips_cleanly_when_chromium_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(graphics_render, "browser_status", lambda: (False, "node is not on PATH"))

    class ExplodingChat:
        def structured(self, *args: object, **kwargs: object) -> object:
            raise AssertionError("chat must not be called when Chromium is unavailable")

    with caplog.at_level("INFO"):
        result = maybe_insert_chart_shot(
            ["Solar grew 45 percent while coal dropped to 18 percent."],
            tmp_path,
            _settings("auto"),
            chat=ExplodingChat(),
        )

    assert result is None
    assert any("chart insert skipped: Chromium unavailable (node is not on PATH)" in r.message for r in caplog.records)


def test_maybe_insert_chart_shot_calls_chart_agent_make_chart_video_and_returns_shot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(graphics_render, "browser_status", lambda: (True, ""))
    rendered_scenes: list[tuple[object, Path]] = []

    def fake_render_scene(spec: object, out_path: Path, *, timeout_s: float = 300.0) -> RenderResult:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"fake-chart-mp4-bytes")
        rendered_scenes.append((spec, out_path))
        return RenderResult(path=out_path, frames=90, width=1080, height=1920, fps=30)

    monkeypatch.setattr(chart_agent, "render_scene", fake_render_scene)

    calls: list[tuple[str, str, Path]] = []
    real_make_chart_video = chart_agent.make_chart_video

    def spy_make_chart_video(request: str, csv_text: str, out: Path, **kwargs: object) -> RenderResult:
        calls.append((request, csv_text, out))
        return real_make_chart_video(request, csv_text, out, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(charts, "make_chart_video", spy_make_chart_video)

    # Also pass a ReplayChat with no "chart_plan" step queued to prove director FakeChat/ReplayChat never breaks!
    replay_chat = ReplayChat([])
    sentences = [
        "Intro hook sentence.",
        "Solar installations reached 450 gigawatts while new coal stayed at 120 gigawatts.",
    ]

    result = maybe_insert_chart_shot(sentences, tmp_path, _settings("auto"), chat=replay_chat)

    assert result is not None
    assert len(calls) == 1
    assert len(rendered_scenes) == 1
    assert replay_chat.calls == []
    expected_out = tmp_path / "media" / "chart_00.mp4"
    assert expected_out.is_file()
    assert result == {
        "path": str(expected_out),
        "rel_path": "media/chart_00.mp4",
        "duration_ms": int(chart_agent.CHART_DURATION_S * 1000),
        "sentence_index": 1,
        "points": [
            {"label": result["points"][0]["label"], "value": 450},
            {"label": result["points"][1]["label"], "value": 120},
        ],
    }


def test_maybe_insert_chart_shot_refuses_invented_llm_numbers_and_never_fails_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(graphics_render, "browser_status", lambda: (True, ""))

    class HallucinatingChat:
        def structured(self, step: str, model: str, system: str, user: str, schema: type, budget: object, **kw: object):
            return schema.model_validate({"chart": "bar", "labels": ["Solar", "Coal"], "values": [999, 18]})

    with caplog.at_level("INFO"):
        result = maybe_insert_chart_shot(
            ["Solar grew 45 percent while coal dropped to 18 percent."],
            tmp_path,
            _settings("auto"),
            chat=HallucinatingChat(),
        )

    assert result is None
    assert any("chart insert skipped:" in r.message for r in caplog.records)


def test_maybe_insert_chart_shot_catches_render_failure_and_never_fails_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(graphics_render, "browser_status", lambda: (True, ""))

    def broken_render(_spec: object, _out: Path, *, timeout_s: float = 300.0) -> RenderResult:
        raise GraphicsRenderError("capture exited 1")

    monkeypatch.setattr(chart_agent, "render_scene", broken_render)

    with caplog.at_level("INFO"):
        result = maybe_insert_chart_shot(
            ["Plan A costs $120 vs Plan B at $45."],
            tmp_path,
            _settings("auto"),
        )

    assert result is None
    assert any("chart insert skipped:" in r.message for r in caplog.records)
