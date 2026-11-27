"""Fresh director QA frames, including a real offline FFmpeg fixture."""

import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from video_studio.director import measure


@pytest.mark.parametrize("timestamp", [-1.0, float("nan"), float("inf"), -float("inf")])
def test_invalid_timestamp_does_not_start_ffmpeg(tmp_path, monkeypatch, timestamp):
    def unexpected(*args, **kwargs):
        pytest.fail("invalid timestamp reached ffmpeg")

    monkeypatch.setattr(measure, "_stderr", unexpected)
    with pytest.raises(measure.MeasureError, match="finite and non-negative"):
        measure.sample_frames(tmp_path / "video.mp4", [timestamp], tmp_path / "qa")


@pytest.mark.parametrize("empty_file", [False, True])
def test_no_frame_cannot_reuse_old_qa_frame(tmp_path, monkeypatch, empty_file):
    out = tmp_path / "qa"
    out.mkdir()
    old = out / "frame_00.jpg"
    old.write_bytes(b"old review frame")

    def no_frame(args):
        if empty_file:
            Path(args[-1]).touch()
        return ""  # Some FFmpeg versions exit zero even if no frame is emitted.

    monkeypatch.setattr(measure, "_stderr", no_frame)
    with pytest.raises(measure.MeasureError, match="No video frame produced at 2.000 s") as exc:
        measure.sample_frames(tmp_path / "video.mp4", [2.0], out)
    assert not exc.value.retryable
    assert old.read_bytes() == b"old review frame"
    assert list(out.iterdir()) == [old]


def test_incomplete_set_does_not_replace_any_existing_frames(tmp_path, monkeypatch):
    out = tmp_path / "qa"
    out.mkdir()
    old = out / "frame_00.jpg"
    old.write_bytes(b"old first frame")

    def first_only(args):
        dest = Path(args[-1])
        if dest.name == "frame_00.jpg":
            dest.write_bytes(b"new first frame")
        return ""

    monkeypatch.setattr(measure, "_stderr", first_only)
    with pytest.raises(measure.MeasureError, match="No video frame produced at 2.000 s"):
        measure.sample_frames(tmp_path / "video.mp4", [0.1, 2.0], out)
    assert old.read_bytes() == b"old first frame"
    assert list(out.iterdir()) == [old]


@pytest.mark.render
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_fresh_frames_from_real_video_replace_prior_attempt(tmp_path):
    video = tmp_path / "fixture.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=108x192:rate=10",
            "-t",
            "1",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-pix_fmt",
            "yuv420p",
            str(video),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    out = tmp_path / "qa"
    out.mkdir()
    old = out / "frame_00.jpg"
    old.write_bytes(b"stale")
    frames = measure.sample_frames(video, [0.1, 0.6], out)
    assert frames == [old, out / "frame_01.jpg"]
    assert frames[0].read_bytes() != frames[1].read_bytes()
    for frame in frames:
        with Image.open(frame) as image:
            assert image.size == (360, 640)
            image.verify()
    assert not list(out.glob(".sample-*"))
