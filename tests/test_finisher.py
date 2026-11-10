"""The finish step for a studio render: DaVinci Resolve when it is available, the ffmpeg video otherwise.

Nothing here starts Resolve. ``finish_with_resolve`` is replaced with a fake, because this Mac has Resolve installed
and a test must never launch it.
"""

import pytest

from video_studio import finisher
from video_studio.config import Settings
from video_studio.resolve_finish import ResolveUnavailableError


def _settings(enabled: bool) -> Settings:
    return Settings(vs_resolve=enabled)  # the field's alias is the env name, so the keyword is vs_resolve


@pytest.fixture
def job(tmp_path):
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    timeline = job_dir / "edit.fcpxml"
    timeline.write_text("<fcpxml/>", encoding="utf-8")
    out = job_dir / "output.mp4"
    out.write_bytes(b"ffmpeg video")
    return job_dir, timeline, out


def test_resolve_is_off_by_default_and_turned_on_by_vs_resolve(monkeypatch):
    monkeypatch.delenv("VS_RESOLVE", raising=False)
    assert Settings().resolve_enabled is False
    monkeypatch.setenv("VS_RESOLVE", "true")
    assert Settings().resolve_enabled is True


def test_resolve_off_keeps_the_ffmpeg_video_and_never_calls_resolve(job, monkeypatch):
    job_dir, timeline, out = job

    def must_not_run(*args, **kwargs):
        raise AssertionError("Resolve must not be called when VS_RESOLVE is off")

    monkeypatch.setattr(finisher, "finish_with_resolve", must_not_run)
    result = finisher.finish_render(_settings(False), job_dir, timeline, out)
    assert result["finisher"] == "ffmpeg"
    assert out.read_bytes() == b"ffmpeg video"


def test_resolve_unavailable_keeps_the_ffmpeg_video_and_says_ffmpeg(job, monkeypatch):
    job_dir, timeline, out = job

    def unavailable(job_dir, timeline_file, out_path, **kwargs):
        raise ResolveUnavailableError("DaVinci Resolve Studio executable was not found")

    monkeypatch.setattr(finisher, "finish_with_resolve", unavailable)
    result = finisher.finish_render(_settings(True), job_dir, timeline, out)
    assert result["finisher"] == "ffmpeg"
    assert "not available" in result["finisher_reason"]
    assert out.read_bytes() == b"ffmpeg video"
    assert not list(job_dir.glob("*.resolve.mp4"))


def test_resolve_failure_of_any_kind_falls_back_to_ffmpeg(job, monkeypatch):
    job_dir, timeline, out = job

    def broken(job_dir, timeline_file, out_path, **kwargs):
        raise ValueError("media is outside the job directory")

    monkeypatch.setattr(finisher, "finish_with_resolve", broken)
    result = finisher.finish_render(_settings(True), job_dir, timeline, out)
    assert result["finisher"] == "ffmpeg"
    assert "ValueError" in result["finisher_reason"]
    assert out.read_bytes() == b"ffmpeg video"


def test_resolve_available_replaces_the_video_with_the_resolve_render(job, monkeypatch):
    job_dir, timeline, out = job
    calls = []

    def fake_resolve(job_dir, timeline_file, out_path, **kwargs):
        calls.append((job_dir, timeline_file, out_path))
        out_path.write_bytes(b"resolve video")
        return object()

    monkeypatch.setattr(finisher, "finish_with_resolve", fake_resolve)
    result = finisher.finish_render(_settings(True), job_dir, timeline, out)
    assert result == {"finisher": "resolve", "finisher_reason": None}
    assert out.read_bytes() == b"resolve video"
    assert len(calls) == 1 and calls[0][1] == timeline
    assert calls[0][2] != out and calls[0][2].suffix == ".mp4"
    assert not calls[0][2].exists()


def test_resolve_output_that_fails_the_check_never_replaces_the_ffmpeg_video(job, monkeypatch):
    job_dir, timeline, out = job

    def fake_resolve(job_dir, timeline_file, out_path, **kwargs):
        out_path.write_bytes(b"wrong length")
        return object()

    def check(path):
        raise RuntimeError("length 9000 ms, wanted 4000 ms")

    monkeypatch.setattr(finisher, "finish_with_resolve", fake_resolve)
    result = finisher.finish_render(_settings(True), job_dir, timeline, out, check=check)
    assert result["finisher"] == "ffmpeg"
    assert "did not pass the check" in result["finisher_reason"]
    assert out.read_bytes() == b"ffmpeg video"
    assert not list(job_dir.glob("*.resolve.mp4"))


def test_check_facts_are_reported_when_resolve_wins(job, monkeypatch):
    job_dir, timeline, out = job

    def fake_resolve(job_dir, timeline_file, out_path, **kwargs):
        out_path.write_bytes(b"resolve video")
        return object()

    monkeypatch.setattr(finisher, "finish_with_resolve", fake_resolve)
    result = finisher.finish_render(
        _settings(True), job_dir, timeline, out, check=lambda p: {"duration_ms": 4000, "size_bytes": 13}
    )
    assert result == {"finisher": "resolve", "finisher_reason": None, "duration_ms": 4000, "size_bytes": 13}
