"""Creative motion contract and end-to-end local A/V fixture (no paid providers)."""

from __future__ import annotations

import hashlib
import math
import shutil
import struct
import subprocess
import uuid
import wave
from array import array

import pytest

from video_studio.db import Upload, UploadStatus, session_scope
from video_studio.graphics.creative_spec import CreativeSpec, compile_scene
from video_studio.graphics.motion_audio import AudioCue
from video_studio.graphics.motion_worker import _check_motion_stream, render_creative_motion
from video_studio.graphics.render import browser_status
from video_studio.ingest import source_path
from video_studio.render import RenderError, probe


def _spec():
    return CreativeSpec.model_validate({
        "width": 320, "height": 240, "fps": 12, "frame_count": 24, "background": "#101820",
        "layers": [{
            "kind": "rectangle", "id": "marker", "width": 24, "height": 24,
            "color": "#FF0000", "end_frame": 24,
            "keyframes": [{"frame": 0, "x": 10, "y": 20}, {"frame": 23, "x": 280, "y": 20}],
        }, {
            "kind": "text", "id": "title", "width": 300, "height": 100, "end_frame": 24,
            "variable": "title", "font_size": 24,
            "keyframes": [{"frame": 0, "x": 10, "y": 80}],
        }],
    })


def _metadata():
    return {"streams": [{
        "codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p",
        "width": 320, "height": 240, "avg_frame_rate": "12/1", "nb_frames": "24",
    }]}


@pytest.mark.parametrize("change", [
    {"nb_frames": "23"}, {"nb_frames": "N/A"}, {"avg_frame_rate": "11/1"},
    {"avg_frame_rate": "0/0"}, {"width": 640}, {"codec_name": "vp9"}, {"pix_fmt": "yuv444p"},
])
def test_motion_metadata_refuses_mismatch(change):
    scene = compile_scene(_spec(), {"title": "Frame clock"})
    info = _metadata()
    info["streams"][0].update(change)
    with pytest.raises(RenderError, match="stream contract"):
        _check_motion_stream(info, scene, with_audio=False)


def test_motion_metadata_audio_contract():
    scene = compile_scene(_spec(), {"title": "Frame clock"})
    info = _metadata()
    _check_motion_stream(info, scene, with_audio=False)
    with pytest.raises(RenderError, match="stream contract"):
        _check_motion_stream(info, scene, with_audio=True)
    info["streams"].append({"codec_type": "audio", "codec_name": "aac"})
    _check_motion_stream(info, scene, with_audio=True)
    with pytest.raises(RenderError, match="stream contract"):
        _check_motion_stream(info, scene, with_audio=False)


def _upload_tone(db, data_dir, tenant, frequency):
    upload_id = uuid.uuid4()
    path = source_path(data_dir, tenant, upload_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = 44100
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(b"".join(
            struct.pack("<h", round(8000 * math.sin(2 * math.pi * frequency * n / rate)))
            for n in range(rate)
        ))
    payload = path.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    db.add(Upload(
        id=upload_id, tenant_id=tenant, filename="tone.wav", size_bytes=len(payload),
        received_bytes=len(payload), status=UploadStatus.READY, container="wav",
        duration_ms=1000, has_audio=True, sha256=digest,
    ))
    db.flush()
    return str(upload_id), digest


def _rms(pcm, start, end):
    samples = pcm[round(start * 44100):round(end * 44100)]
    return math.sqrt(sum(s * s for s in samples) / len(samples))


@pytest.mark.db
@pytest.mark.render
def test_real_creative_motion_two_pinned_cues(make_tenant, data_dir, tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe unavailable")
    ok, reason = browser_status()
    if not ok:
        pytest.skip(f"Chromium unavailable: {reason}")
    tenant = uuid.UUID(make_tenant()[0])
    out = tmp_path / "motion.mp4"
    with session_scope() as db:
        first, d1 = _upload_tone(db, data_dir, tenant, 440)
        second, d2 = _upload_tone(db, data_dir, tenant, 880)
        cues = [
            AudioCue(asset_id=first, asset_sha256=d1, start_frame=3, end_frame=9),
            AudioCue(asset_id=second, asset_sha256=d2, start_frame=15, end_frame=21, gain_db=-6),
        ]
        assert render_creative_motion(
            db, tenant, data_dir, out, _spec(), cues, variables={"title": "Frame clock"}, timeout_s=60,
        ) == out
    info = probe(out)
    _check_motion_stream(info, compile_scene(_spec(), {"title": "Frame clock"}), with_audio=True)
    assert abs(float(info["format"]["duration"]) - 2) <= 1 / 12
    raw = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(out), "-map", "0:a:0", "-ac", "1", "-ar", "44100",
         "-f", "s16le", "pipe:1"],
        capture_output=True, check=True, timeout=30,
    ).stdout
    pcm = array("h")
    pcm.frombytes(raw)
    # Exclude AAC boundary transients; check silence and the gain-adjusted cues.
    assert min(_rms(pcm, 0.35, 0.65), _rms(pcm, 1.35, 1.65)) > 500
    assert max(_rms(pcm, 0.05, 0.15), _rms(pcm, 0.9, 1.1), _rms(pcm, 1.85, 1.95)) < 100
    assert 0.4 < _rms(pcm, 1.35, 1.65) / _rms(pcm, 0.35, 0.65) < 0.6
    assert list(tmp_path.iterdir()) == [out]
