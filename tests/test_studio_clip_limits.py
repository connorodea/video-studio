"""Worker-level clip boundaries and a real local render, independent of PostgreSQL.

The render substitutes only project/source lookup. It uses synthetic speech timings, not a live ASR model,
and exercises the actual clip selector, FFmpeg renderer, captions and encoded audio/video.
"""

import hashlib
import json
import re
import shutil
import subprocess
import uuid

import pytest
from PIL import Image

from video_studio.config import Settings
from video_studio.db import Job, StudioProject
from video_studio.edit_ops import Word
from video_studio.render import RenderError
from video_studio.studio import jobs
from video_studio.studio.sources import Source, probe
from video_studio.studio.transcript import Transcript


def context(tmp_path, *, max_seconds=60, limit_ms=60_000):
    job = Job(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        topic="Clipping regression",
        kind="studio_clips",
        options={"count": 1, "min_seconds": 5, "max_seconds": max_seconds, "caption_style": "pop"},
    )
    directory = tmp_path / "output"
    directory.mkdir(exist_ok=True)
    return jobs.Context(
        job,
        Settings(data_dir=tmp_path, render_timeout_s=120),
        directory,
        lambda stage: None,
        lambda: False,
        lambda fraction, detail: None,
        limit_ms,
    )


def timed_words(start_ms=0):
    sentence = "Useful clips explain one complete idea.".split()
    return tuple(Word(sentence[i % len(sentence)], start_ms + i * 500, start_ms + i * 500 + 450) for i in range(24))


def source_project(ctx, source, words, monkeypatch):
    project = StudioProject(
        id=uuid.uuid4(),
        tenant_id=ctx.job.tenant_id,
        name="Synthetic clipping fixture",
        duration_ms=source.duration_ms,
        transcript=Transcript(words, "en", "synthetic-test").to_json(),
    )
    monkeypatch.setattr(jobs, "load_project", lambda job: project)
    monkeypatch.setattr(jobs, "locate", lambda settings, project: source)
    return project


@pytest.mark.parametrize("max_seconds", [61, 180])
def test_worker_rejects_over_limit_requests_before_reading_media(tmp_path, monkeypatch, max_seconds):
    def unexpected_read(job):
        pytest.fail("over-limit jobs must fail before loading media")

    monkeypatch.setattr(jobs, "load_project", unexpected_read)
    with pytest.raises(RenderError, match="60 s per-video limit"):
        jobs.run_clips(context(tmp_path, max_seconds=max_seconds))


def test_clip_limit_does_not_discard_highlights_late_in_the_source(tmp_path, monkeypatch):
    ctx = context(tmp_path)
    source = Source(tmp_path / "source.mp4", "mov", True, True, 120_000, 640, 360, 30)
    source_project(ctx, source, timed_words(90_000), monkeypatch)
    monkeypatch.setattr("video_studio.caption_pipeline.subject_center", lambda *args: 0.5)
    rendered = []

    def render(source, edl, words, out, work, options, timeout, progress):
        rendered.append(edl)
        out.write_bytes(b"fixture")
        return {"duration_ms": edl.duration_ms}

    monkeypatch.setattr(jobs, "render_cut", render)
    result = jobs.run_clips(ctx)
    assert rendered and result["clips"][0]["start_ms"] >= 90_000
    assert 5_000 <= result["clips"][0]["duration_ms"] <= 60_000


@pytest.mark.render
@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg tools are required")
def test_clipping_worker_renders_captioned_vertical_h264_with_audible_audio(tmp_path, monkeypatch):
    source_path = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=0x14243a:s=640x360:r=30:d=12",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=12",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(source_path),
        ],
        check=True, capture_output=True, timeout=60,
    )  # fmt: skip
    ctx = context(tmp_path, max_seconds=10)
    source_project(ctx, probe(source_path, "mov"), timed_words(), monkeypatch)
    result = jobs.run_clips(ctx)
    clip = result["clips"][0]
    output = ctx.dir / clip["file"]
    assert output.stat().st_size > 0
    info = json.loads(
        subprocess.run(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(output)],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
    )
    streams = {stream["codec_type"]: stream for stream in info["streams"]}
    assert streams["video"]["codec_name"] == "h264"
    assert (streams["video"]["width"], streams["video"]["height"]) == (1080, 1920)
    assert streams["audio"]["codec_name"] == "aac"
    timeline_ms = clip["end_ms"] - clip["start_ms"]
    assert abs(float(info["format"]["duration"]) * 1000 - timeline_ms) <= 150
    volume = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(output), "-vn", "-af", "volumedetect", "-f", "null", "-"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stderr
    peak = re.search(r"max_volume: (-?[\d.]+) dB", volume)
    assert peak is not None and float(peak.group(1)) > -60, volume
    frame = ctx.dir / "caption-check.png"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-ss", "0.8", "-i", str(output), "-frames:v", "1", str(frame)],
        check=True,
        capture_output=True,
        timeout=30,
    )
    with Image.open(frame) as picture:
        # The source is a uniform dark blue. Bright text/highlight pixels prove captions were burned in.
        colors = picture.convert("RGB").getcolors(picture.width * picture.height)
        assert colors is not None
        bright = sum(count for count, (r, g, _) in colors if r > 120 and g > 120)
    assert bright > 100, "the output frame contains no visible caption text"
    assert json.loads((ctx.dir / "clips.json").read_text())[0] == clip
    assert clip["size_bytes"] == output.stat().st_size
    assert clip["sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()


def test_worker_rejects_negative_legacy_count_before_reading_source(tmp_path, monkeypatch):
    ctx = context(tmp_path)
    ctx.options["count"] = -1

    def unexpected_read(job):
        pytest.fail("invalid count must not reach the selector or media")

    monkeypatch.setattr(jobs, "load_project", unexpected_read)
    with pytest.raises(RenderError, match="invalid clip count"):
        jobs.run_clips(ctx)


def test_worker_does_not_publish_bundle_that_exceeds_the_reserved_duration(tmp_path, monkeypatch):
    ctx = context(tmp_path, max_seconds=10)
    source = Source(tmp_path / "source.mp4", "mov", True, True, 12_000, 640, 360, 30)
    source_project(ctx, source, timed_words(), monkeypatch)
    monkeypatch.setattr("video_studio.caption_pipeline.subject_center", lambda *args: 0.5)
    monkeypatch.setattr(jobs, "render_cut", lambda *args: {"duration_ms": 10_001})

    with pytest.raises(RenderError, match="rendered clip exceeds the requested duration limit"):
        jobs.run_clips(ctx)
    assert not (ctx.dir / "clips.json").exists()
