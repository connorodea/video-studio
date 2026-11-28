"""Internal creative motion worker seam, using existing graphics and Timeline renderers.

Inputs are already admitted by the worker. Images must be tenant-authorized bytes;
audio uploads are reauthorized and content-pinned at execution. Output paths and
temporary directories are server-owned. This is not a public job or billing API.
"""

from __future__ import annotations

import hashlib
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from fractions import Fraction
from pathlib import Path

from sqlalchemy.orm import Session

from video_studio.graphics.audio_stage import stage_motion_audio
from video_studio.graphics.creative_spec import CreativeSpec, compile_scene
from video_studio.graphics.motion_audio import AudioCue, build_motion_timeline
from video_studio.graphics.render import render_scene
from video_studio.graphics.scene import SceneSpec
from video_studio.objectstore import S3ObjectStore
from video_studio.render import RenderError, _ffmpeg, _run, probe, render, verify_output
from video_studio.timeline import Asset, Provenance


def _check_stream_clock(stream: dict, expected: Fraction, tolerance: Fraction) -> None:
    """Check the stream itself, not the longest stream's container duration."""
    time_base = Fraction(stream["time_base"])
    if time_base <= 0:
        raise ValueError("invalid stream time base")
    start = int(stream["start_pts"]) * time_base
    duration = int(stream["duration_ts"]) * time_base
    if abs(start) > time_base or duration <= 0 or abs(duration - expected) > tolerance + time_base:
        raise ValueError("stream clock mismatch")


def _check_motion_stream(info: dict, scene: SceneSpec, *, with_audio: bool) -> None:
    """Require exact video frames and bounded audio/video stream clocks."""
    try:
        streams = info["streams"]
        video = [s for s in streams if s["codec_type"] == "video"]
        audio = [s for s in streams if s["codec_type"] == "audio"]
        if len(video) != 1 or len(audio) != int(with_audio) or len(streams) != 1 + int(with_audio):
            raise ValueError("stream count")
        v = video[0]
        if (
            v["codec_name"] != "h264"
            or v["pix_fmt"] != "yuv420p"
            or (v["width"], v["height"]) != (scene.width, scene.height)
            or Fraction(v["avg_frame_rate"]) != scene.fps
            or int(v["nb_frames"]) != scene.frame_count
        ):
            raise ValueError("stream metadata")
        expected = Fraction(scene.frame_count, scene.fps)
        _check_stream_clock(v, expected, Fraction(0))
        if with_audio:
            a = audio[0]
            if a["codec_name"] != "aac" or int(a["sample_rate"]) != 44100:
                raise ValueError("audio stream metadata")
            # Canonical Timeline rounds to milliseconds; AAC-LC encodes 1024-sample blocks.
            _check_stream_clock(a, expected, Fraction(1024, 44100) + Fraction(1, 1000))
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise RenderError("motion output does not match the scene stream contract") from exc


def _verify_decodable(path: Path, *, timeout_s: int) -> None:
    """Decode both streams; intact MP4 metadata does not prove playable samples."""
    try:
        _run(
            [
                _ffmpeg(), "-v", "error", "-nostdin", "-xerror", "-threads", "1",
                "-err_detect", "explode", "-protocol_whitelist", "file", "-i", str(path),
                "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-",
            ],
            timeout_s,
        )
    except (RenderError, OSError) as exc:
        raise RenderError("creative motion output failed strict A/V decode") from exc


def render_creative_motion(
    db: Session,
    tenant_id: uuid.UUID,
    data_dir: Path,
    out_path: Path,
    spec: CreativeSpec,
    cues: Sequence[AudioCue] = (),
    *,
    variables: Mapping[str, str] | None = None,
    resolved_images: Mapping[str, bytes] | None = None,
    object_store: S3ObjectStore | None = None,
    timeout_s: int = 300,
) -> Path:
    """Compile, stage, render and verify before replacing a server-owned MP4.

    The timeout is per existing renderer subprocess, not a total job deadline.
    The DB session and outer job admission/cancellation are caller-owned.
    The server selects local or S3 audio storage; temporary asset paths are
    never durable job inputs.
    """
    out = Path(out_path)
    if out.suffix != ".mp4":
        raise ValueError("creative motion output must be .mp4")
    if type(timeout_s) is not int or not 1 <= timeout_s <= 3600:
        raise ValueError("timeout_s must be an integer in [1, 3600]")
    scene = compile_scene(spec, variables, resolved_images=resolved_images)
    cues = tuple(cues)
    # Use a private directory on the output filesystem, so publication is atomic.
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="creative-motion-", dir=out.parent) as directory:
        root = Path(directory)
        motion = root / "motion.mp4"
        visual = Asset(
            id="creative-motion",
            kind="video",
            path=motion.name,
            sha256="0" * 64,
            provenance=Provenance(source="render", license="generated"),
        )
        with stage_motion_audio(db, tenant_id, data_dir, root, cues, object_store=object_store) as audio:
            # Validate the cue bounds and source durations before expensive capture.
            build_motion_timeline(scene, visual, cues, resolved_audio=audio)
            render_scene(scene, motion, timeout_s=timeout_s)
            _check_motion_stream(probe(motion), scene, with_audio=False)
            with motion.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            visual = visual.model_copy(update={"sha256": digest})
            timeline = build_motion_timeline(scene, visual, cues, resolved_audio=audio)
            candidate = root / "candidate.mp4"
            render(timeline, root, root / "work", candidate, timeout_s=timeout_s)
            verify_output(candidate, timeline)
            _check_motion_stream(probe(candidate), scene, with_audio=True)
            _verify_decodable(candidate, timeout_s=timeout_s)
            candidate.replace(out)
    return out
