"""Unit and real-FFmpeg/librosa integration tests for the `beats` motion engine."""

from __future__ import annotations

import importlib.util
import json
import math
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from video_studio.motion import ENGINES, get_engine
from video_studio.motion.base import MotionSpecError
from video_studio.motion.engines.beats import Engine, analyze_audio, compute_beat_cuts, probe_media
from video_studio.motion.registry import list_engines


def _write_click_track(path: Path, duration_s: float = 6.0, bpm: float = 120.0, sr: int = 22050) -> Path:
    """Synthesize a crisp percussive click track WAV at exact `bpm` for deterministic beat tracking."""
    n_samples = int(round(duration_s * sr))
    audio = np.zeros(n_samples, dtype=np.float32)
    period_s = 60.0 / bpm
    click_len = int(0.03 * sr)
    t_click = np.arange(click_len, dtype=np.float32) / sr
    # Sharp percussive impulse: decaying 1 kHz + 2.5 kHz burst.
    click = (0.7 * np.sin(2.0 * math.pi * 1000.0 * t_click) + 0.3 * np.sin(2.0 * math.pi * 2500.0 * t_click)) * np.exp(
        -t_click * 140.0
    )
    beat_idx = 0
    while True:
        t0 = beat_idx * period_s
        start = int(round(t0 * sr))
        if start >= n_samples:
            break
        end = min(n_samples, start + click_len)
        gain = 0.95 if beat_idx % 4 == 0 else 0.72
        audio[start:end] += gain * click[: end - start]
        beat_idx += 1

    pcm = np.clip(audio, -1.0, 1.0)
    pcm16 = (pcm * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())
    return path


def _make_color_clip(path: Path, color: str, duration_s: float = 2.0, size: str = "540x960") -> Path:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s={size}:r=30:d={duration_s}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        str(path),
    ]
    subprocess.run(cmd, check=True, timeout=60)
    return path


def _sample_frame_rgb(video: Path, at_s: float, out_png: Path) -> tuple[int, int, int]:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-ss",
        f"{at_s:.3f}",
        "-i",
        str(video),
        "-frames:v",
        "1",
        str(out_png),
    ]
    subprocess.run(cmd, check=True, timeout=30)
    with Image.open(out_png) as img:
        rgb = img.convert("RGB")
        return rgb.getpixel((rgb.width // 2, rgb.height // 2))


def test_registry_registers_beats_and_imports_lazily():
    assert "beats" in ENGINES
    engine = get_engine("beats")
    assert engine.name == "beats"
    assert engine.license == "ISC"
    rows = list_engines()
    assert any(r["name"] == "beats" and r["license"] == "ISC" for r in rows)
    with pytest.raises(KeyError):
        get_engine("does-not-exist")


def test_available_reports_missing_librosa_without_crashing(monkeypatch):
    real_find = importlib.util.find_spec

    def fake_find(name, *args, **kwargs):
        if name == "librosa":
            return None
        return real_find(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", fake_find)
    ok, reason = Engine().available()
    assert ok is False
    assert "librosa" in reason
    assert "beats" in reason


def test_templates_have_valid_schema_metadata():
    templates = Engine().templates()
    ids = {t["id"] for t in templates}
    assert ids == {"beat_cut", "beat_pulse_captions"}
    for tpl in templates:
        assert tpl["summary"]
        assert tpl["params"]["type"] == "object"
        assert "audio" in tpl["params"]["properties"]


def test_validate_accepts_valid_specs_and_rejects_bad_fields():
    engine = Engine()
    engine.validate(
        {
            "template": "beat_cut",
            "audio": "track.wav",
            "clips": ["a.mp4", "b.mp4"],
            "cut_every_n_beats": 2,
            "width": 1080,
            "height": 1920,
            "fps": 30,
        }
    )
    engine.validate(
        {
            "template": "beat_pulse_captions",
            "audio": "track.wav",
            "captions": ["Drop", {"text": "Now", "beat": 2}],
            "pulse_scale": 1.2,
            "bg_color": "#112233",
            "text_color": "#ffffff",
            "accent_color": "#ffcc00",
        }
    )

    with pytest.raises(MotionSpecError) as exc_info:
        engine.validate(
            {
                "template": "beat_cut",
                "audio": "",
                "clips": [],
                "width": 1081,
                "cut_every_n_beats": 0,
                "unexpected": True,
            }
        )
    paths = {e["path"] for e in exc_info.value.errors}
    assert {"/audio", "/clips", "/width", "/cut_every_n_beats", "/unexpected"} <= paths

    with pytest.raises(MotionSpecError) as cap_exc:
        engine.validate(
            {
                "template": "beat_pulse_captions",
                "audio": "a.wav",
                "captions": [{"text": "hi", "start_s": 2.0, "end_s": 1.0}],
                "bg_color": "red",
                "pulse_scale": 3.0,
            }
        )
    cap_paths = {e["path"] for e in cap_exc.value.errors}
    assert {"/captions/0/end_s", "/bg_color", "/pulse_scale"} <= cap_paths


def test_compute_beat_cuts_produces_contiguous_segments():
    segs = compute_beat_cuts([0.5, 1.0, 1.5, 2.0, 2.5, 3.0], 3.5, cut_every_n_beats=2, fps=30.0)
    assert segs[0][0] == 0
    assert segs[-1][1] == round(3.5 * 30.0)
    for (_, prev_end), (next_start, _) in zip(segs[:-1], segs[1:], strict=True):
        assert prev_end == next_start
    assert len(segs) == 4


@pytest.mark.render
def test_integration_real_6s_1080x1920_beat_cut_and_ffprobe(tmp_path):
    engine = Engine()
    ok, reason = engine.available()
    assert ok, f"beats engine must be available for integration test: {reason}"

    click_wav = _write_click_track(tmp_path / "click_120bpm.wav", duration_s=6.0, bpm=120.0)
    analysis = analyze_audio(click_wav)
    assert 5.9 <= analysis["duration_s"] <= 6.1
    assert 105.0 <= analysis["tempo_bpm"] <= 135.0
    assert analysis["beat_count"] >= 8
    assert len(analysis["onset_strength"]["per_beat"]) == analysis["beat_count"]
    assert len(analysis["sections"]) >= 1

    red_clip = _make_color_clip(tmp_path / "red.mp4", "0xff0000", duration_s=2.5)
    blue_clip = _make_color_clip(tmp_path / "blue.mp4", "0x0000ff", duration_s=2.5)
    out_mp4 = tmp_path / "beat_cut_6s.mp4"

    result = engine.render(
        {
            "template": "beat_cut",
            "audio": str(click_wav),
            "clips": [str(red_clip), str(blue_clip)],
            "cut_every_n_beats": 2,
            "width": 1080,
            "height": 1920,
            "fps": 30,
            "duration_s": 6.0,
        },
        out_mp4,
    )

    assert out_mp4.is_file() and out_mp4.stat().st_size > 10_000
    assert result.width == 1080
    assert result.height == 1920
    assert 5.85 <= result.duration_s <= 6.15
    assert result.meta["segment_count"] >= 4

    # Independent ffprobe verification of streams, dimensions, duration, and codecs.
    raw = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(out_mp4)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    probed = json.loads(raw.stdout)
    streams = probed["streams"]
    v = next(s for s in streams if s["codec_type"] == "video")
    a = next(s for s in streams if s["codec_type"] == "audio")
    assert (int(v["width"]), int(v["height"])) == (1080, 1920)
    assert v["codec_name"] == "h264"
    assert a["codec_name"] == "aac"
    assert 5.85 <= float(probed["format"]["duration"]) <= 6.15

    # Verify the first two beat-cut segments actually alternated between red and blue clips.
    cuts = result.meta["cut_times"]
    assert len(cuts) >= 3
    mid0 = (cuts[0] + cuts[1]) / 2.0
    mid1 = (cuts[1] + cuts[2]) / 2.0
    r0, _, b0 = _sample_frame_rgb(out_mp4, mid0, tmp_path / "f0.png")
    r1, _, b1 = _sample_frame_rgb(out_mp4, mid1, tmp_path / "f1.png")
    assert r0 > 180 and b0 < 60, f"expected red in segment 0 at {mid0}s, got {(r0, b0)}"
    assert b1 > 180 and r1 < 60, f"expected blue in segment 1 at {mid1}s, got {(r1, b1)}"


@pytest.mark.render
def test_integration_beat_pulse_captions_renders_1080x1920_mp4(tmp_path):
    engine = Engine()
    ok, reason = engine.available()
    assert ok, reason

    click_wav = _write_click_track(tmp_path / "click_3s.wav", duration_s=3.0, bpm=120.0)
    out_mp4 = tmp_path / "pulse_captions.mp4"
    result = engine.render(
        {
            "template": "beat_pulse_captions",
            "audio": str(click_wav),
            "captions": ["FEEL THE BEAT", "SYNCED CUTS"],
            "width": 1080,
            "height": 1920,
            "fps": 30,
            "duration_s": 3.0,
            "pulse_scale": 1.2,
        },
        out_mp4,
    )
    facts = probe_media(out_mp4)
    assert facts["has_video"] and facts["has_audio"]
    assert (facts["width"], facts["height"]) == (1080, 1920)
    assert 2.85 <= facts["duration_s"] <= 3.15
    assert result.meta["template"] == "beat_pulse_captions"
