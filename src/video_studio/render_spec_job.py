"""Deterministic FFmpeg compositor runner and frame previewer for RenderSpec v1.

Adapts ``RenderSpec`` directly into ``video_studio.timeline.Timeline`` and
``video_studio.graphics.creative_spec.CreativeSpec`` and renders via
``video_studio.render.render(..., deterministic=True)``.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import shutil
import stat
import subprocess
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PIL import Image
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from video_studio.asset_library import VIDEO_SUFFIXES, library_dir
from video_studio.db import Job, JobStatus, Upload, UploadStatus, session_scope, utcnow
from video_studio.graphics.creative_spec import compile_scene, image_refs
from video_studio.graphics.render import GraphicsRenderError, render_scene
from video_studio.ingest import source_path
from video_studio.objectstore import S3ObjectStore, from_settings, object_key, upload_key
from video_studio.pipeline import Cancelled
from video_studio.proc import OutputLimitExceeded, run_bounded
from video_studio.render import (
    RenderError,
    _ffmpeg,
    _hex_rgba,
    _run,
    probe,
    render,
    render_caption_png,
    render_card_png,
    verify_output,
)
from video_studio.render_spec import (
    AudioClipSpec,
    CaptionClipSpec,
    ImageClipSpec,
    MotionClipSpec,
    RenderSpec,
    TextClipSpec,
    VideoClipSpec,
    build_combined_motion_spec,
)
from video_studio.storage import DOWNLOADABLE, job_dir
from video_studio.studio import usage as meter
from video_studio.timeline import (
    Asset,
    AudioClip,
    Caption,
    CaptionStyle,
    Card,
    CutFx,
    Provenance,
    Timeline,
    VisualClip,
)
from video_studio.usage import RESERVED_RENDER_MS, TIMELINE_RENDER_KIND

if TYPE_CHECKING:
    from video_studio.studio.jobs import Context

log = logging.getLogger(__name__)

OUTPUT_FILES = {"mp4": "output.mp4", "mov": "output.mov", "webm": "output.webm"}

_DETERMINISTIC_X264 = "threads=1:sliced-threads=0:non-deterministic=0"
_BITEXACT_FLAGS = ["-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact", "-map_metadata", "-1"]


def _sha256_file(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _write_solid_png(path: Path, width: int, height: int, hex_color: str) -> str:
    rgba = _hex_rgba(hex_color)
    img = Image.new("RGBA", (width, height), rgba).convert("RGB")
    img.save(path, format="PNG", compress_level=6)
    return _sha256_file(path)


def _generate_audio_wav(
    path: Path,
    *,
    duration_ms: int,
    sample_rate: int,
    channels: int,
    tone_hz: float | None = None,
    fade_in_ms: int = 0,
    fade_out_ms: int = 0,
    timeout_s: int = 60,
) -> str:
    dur_s = duration_ms / 1000
    cl = "mono" if channels == 1 else "stereo"
    if tone_hz is not None:
        src_filter = f"sine=frequency={tone_hz:.6g}:sample_rate={sample_rate}:duration={dur_s:.6f}"
        af_parts = [f"aformat=sample_rates={sample_rate}:channel_layouts={cl}"]
    else:
        src_filter = f"anullsrc=r={sample_rate}:cl={cl}"
        af_parts = [f"atrim=0:{dur_s:.6f}"]
    if fade_in_ms > 0:
        af_parts.append(f"afade=t=in:st=0:d={fade_in_ms / 1000:.6f}")
    if fade_out_ms > 0:
        st = max(0.0, (duration_ms - fade_out_ms) / 1000)
        af_parts.append(f"afade=t=out:st={st:.6f}:d={fade_out_ms / 1000:.6f}")
    _run(
        [
            _ffmpeg(),
            "-hide_banner",
            "-y",
            "-threads",
            "1",
            "-f",
            "lavfi",
            "-i",
            src_filter,
            "-af",
            ",".join(af_parts),
            "-t",
            f"{dur_s:.6f}",
            "-fflags",
            "+bitexact",
            "-flags:a",
            "+bitexact",
            "-map_metadata",
            "-1",
            "-c:a",
            "pcm_s16le",
            "-ar",
            str(sample_rate),
            "-ac",
            str(channels),
            str(path),
        ],
        timeout_s,
    )
    return _sha256_file(path)


def _copy_safe_file(src: Path, dest: Path, expected_sha256: str | None = None) -> str:
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    hasher = hashlib.sha256()
    with os.fdopen(fd, "rb") as reader:
        info = os.fstat(reader.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise RenderError("source asset is not a regular file")
        with dest.open("wb") as writer:
            while chunk := reader.read(1 << 20):
                hasher.update(chunk)
                writer.write(chunk)
    digest = hasher.hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        dest.unlink(missing_ok=True)
        raise RenderError("source asset digest mismatch")
    return digest


def _stage_upload(
    db: Session,
    tenant_id: uuid.UUID,
    data_dir: Path,
    upload_id: uuid.UUID,
    dest_dir: Path,
    *,
    expected_sha256: str | None = None,
    object_store: S3ObjectStore | None = None,
) -> tuple[Path, Upload, str]:
    row = db.scalar(
        select(Upload).where(
            Upload.id == upload_id,
            Upload.tenant_id == tenant_id,
            Upload.status == UploadStatus.READY,
            Upload.deleted_at.is_(None),
        )
    )
    if row is None:
        raise RenderError(f"upload {upload_id} is unavailable")
    if expected_sha256 is not None and row.sha256 != expected_sha256:
        raise RenderError(f"upload {upload_id} digest mismatch")
    suffix = Path(row.filename).suffix.lower() or ".bin"
    dest = dest_dir / f"upload_{upload_id.hex}{suffix}"
    if not dest.exists():
        if object_store is not None:
            object_store.get_file(upload_key(tenant_id, upload_id), dest)
            digest = _sha256_file(dest)
            if row.sha256 and digest != row.sha256:
                dest.unlink(missing_ok=True)
                raise RenderError(f"upload {upload_id} object digest mismatch")
        else:
            src = source_path(data_dir, tenant_id, upload_id)
            if not src.is_file():
                raise RenderError(f"upload {upload_id} file is missing")
            digest = _copy_safe_file(src, dest, expected_sha256=row.sha256 or expected_sha256)
    else:
        digest = _sha256_file(dest)
    return dest, row, digest


def _stage_tenant_asset(
    tenant_id: uuid.UUID,
    data_dir: Path,
    asset_name: str,
    dest_dir: Path,
    *,
    expected_sha256: str | None = None,
) -> tuple[Path, str]:
    base = library_dir(data_dir, tenant_id).resolve()
    src = base / asset_name
    if (
        Path(asset_name).suffix.lower() not in VIDEO_SUFFIXES
        or not src.is_file()
        or src.is_symlink()
        or src.resolve().parent != base
    ):
        raise RenderError(f"tenant asset {asset_name!r} is unavailable")
    dest = dest_dir / f"asset_{asset_name}"
    if not dest.exists():
        digest = _copy_safe_file(src, dest, expected_sha256=expected_sha256)
    else:
        digest = _sha256_file(dest)
        if expected_sha256 is not None and digest != expected_sha256:
            raise RenderError(f"tenant asset {asset_name!r} digest mismatch")
    return dest, digest


def _fit_filter(width: int, height: int, fit: str, bg_hex: str) -> str:
    if fit == "fill":
        return f"scale={width}:{height}:flags=lanczos,setsar=1"
    if fit == "contain":
        bg = bg_hex.lstrip("#")[:6]
        return (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x{bg},setsar=1"
        )
    return f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height},setsar=1"


def _trim_video_source(
    src: Path,
    dest: Path,
    *,
    in_ms: int,
    duration_ms: int,
    width: int,
    height: int,
    fps: int,
    fit: str,
    bg_hex: str,
    timeout_s: int,
) -> str:
    """Deterministically slice `[in_ms, in_ms + duration_ms)` from a video file into a frame-0 segment."""
    frames = max(1, round(duration_ms * fps / 1000))
    vf = (
        f"{_fit_filter(width, height, fit, bg_hex)},fps={fps},"
        "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
    )
    cmd = [
        _ffmpeg(),
        "-hide_banner",
        "-y",
        "-threads",
        "1",
        "-filter_threads",
        "1",
        "-protocol_whitelist",
        "file",
        "-ss",
        f"{in_ms / 1000:.6f}",
        "-i",
        str(src),
        "-vf",
        vf,
        "-frames:v",
        str(frames),
        "-an",
        "-fflags",
        "+bitexact",
        "-flags:v",
        "+bitexact",
        "-map_metadata",
        "-1",
        "-sws_flags",
        "accurate_rnd+bitexact",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-x264-params",
        _DETERMINISTIC_X264,
        "-r",
        str(fps),
        str(dest),
    ]
    _run(cmd, timeout_s)
    return _sha256_file(dest)


def _trim_audio_source(
    src: Path,
    dest: Path,
    *,
    in_ms: int,
    duration_ms: int,
    sample_rate: int,
    channels: int,
    fade_in_ms: int = 0,
    fade_out_ms: int = 0,
    timeout_s: int = 60,
) -> str:
    cl = "mono" if channels == 1 else "stereo"
    start_s = in_ms / 1000
    end_s = (in_ms + duration_ms) / 1000
    af_parts = [
        f"aresample={sample_rate}",
        f"aformat=sample_rates={sample_rate}:channel_layouts={cl}",
        f"atrim=start={start_s:.6f}:end={end_s:.6f}",
        "asetpts=PTS-STARTPTS",
    ]
    if fade_in_ms > 0:
        af_parts.append(f"afade=t=in:st=0:d={fade_in_ms / 1000:.6f}")
    if fade_out_ms > 0:
        st = max(0.0, (duration_ms - fade_out_ms) / 1000)
        af_parts.append(f"afade=t=out:st={st:.6f}:d={fade_out_ms / 1000:.6f}")
    _run(
        [
            _ffmpeg(),
            "-hide_banner",
            "-y",
            "-threads",
            "1",
            "-filter_threads",
            "1",
            "-protocol_whitelist",
            "file",
            "-i",
            str(src),
            "-vn",
            "-af",
            ",".join(af_parts),
            "-t",
            f"{duration_ms / 1000:.6f}",
            "-fflags",
            "+bitexact",
            "-flags:a",
            "+bitexact",
            "-map_metadata",
            "-1",
            "-c:a",
            "pcm_s16le",
            "-ar",
            str(sample_rate),
            "-ac",
            str(channels),
            str(dest),
        ],
        timeout_s,
    )
    return _sha256_file(dest)


def _has_audio_stream(path: Path) -> bool:
    try:
        info = probe(path)
    except Exception:
        return False
    return any(stream.get("codec_type") == "audio" for stream in info.get("streams", []))


def _apply_extra_overlays(
    base_mp4: Path,
    overlays: list[tuple[Path, int, int, int, int, float]],
    out_mp4: Path,
    *,
    fps: int,
    audio_sample_rate: int,
    audio_channels: int,
    timeout_s: int,
) -> Path:
    """Composite secondary visual / custom-styled text overlays deterministically on top of ``base_mp4``."""
    if not overlays:
        return base_mp4
    inputs: list[str] = ["-i", str(base_mp4)]
    filters: list[str] = []
    v_label = "0:v"
    for idx, (ov_path, start_ms, end_ms, x, y, opacity) in enumerate(overlays):
        in_idx = idx + 1
        inputs += ["-threads", "1", "-protocol_whitelist", "file", "-i", str(ov_path)]
        ov_label = f"ov{idx}"
        if opacity < 1.0:
            filters.append(f"[{in_idx}:v]format=rgba,colorchannelmixer=aa={opacity:.4f}[{ov_label}]")
        else:
            filters.append(f"[{in_idx}:v]format=rgba[{ov_label}]")
        nxt = f"vc{idx}"
        st, en = start_ms / 1000, end_ms / 1000
        filters.append(
            f"[{v_label}][{ov_label}]overlay=x={x}:y={y}:eof_action=pass:enable='gte(t,{st:.3f})*lt(t,{en:.3f})'[{nxt}]"
        )
        v_label = nxt
    graph = out_mp4.parent / "extra_overlays.txt"
    graph.write_text(";\n".join(filters))
    _run(
        [
            _ffmpeg(),
            "-hide_banner",
            "-y",
            *inputs,
            "-/filter_complex",
            str(graph),
            "-map",
            f"[{v_label}]",
            "-map",
            "0:a",
            "-threads",
            "1",
            "-filter_threads",
            "1",
            "-filter_complex_threads",
            "1",
            *_BITEXACT_FLAGS,
            "-sws_flags",
            "accurate_rnd+bitexact",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-x264-params",
            _DETERMINISTIC_X264,
            "-r",
            str(fps),
            "-c:a",
            "copy",
            "-ar",
            str(audio_sample_rate),
            "-ac",
            str(audio_channels),
            "-movflags",
            "+faststart",
            str(out_mp4),
        ],
        timeout_s,
    )
    return out_mp4


def _transcode_format(src_mp4: Path, dest: Path, fmt: str, *, fps: int, timeout_s: int) -> Path:
    if fmt == "mp4":
        if src_mp4 != dest:
            shutil.copyfile(src_mp4, dest)
        return dest
    if fmt == "mov":
        _run(
            [
                _ffmpeg(),
                "-hide_banner",
                "-y",
                "-threads",
                "1",
                "-i",
                str(src_mp4),
                "-c",
                "copy",
                *_BITEXACT_FLAGS,
                "-movflags",
                "+faststart",
                str(dest),
            ],
            timeout_s,
        )
        return dest
    if fmt == "webm":
        _run(
            [
                _ffmpeg(),
                "-hide_banner",
                "-y",
                "-threads",
                "1",
                "-i",
                str(src_mp4),
                *_BITEXACT_FLAGS,
                "-c:v",
                "libvpx-vp9",
                "-crf",
                "30",
                "-b:v",
                "0",
                "-row-mt",
                "0",
                "-r",
                str(fps),
                "-c:a",
                "libopus",
                "-b:a",
                "128k",
                str(dest),
            ],
            timeout_s,
        )
        return dest
    raise RenderError(f"unsupported output format {fmt!r}")


def render_spec_sync(
    spec: RenderSpec,
    out_path: Path,
    work_dir: Path,
    *,
    db: Session | None = None,
    tenant_id: uuid.UUID | None = None,
    data_dir: Path | None = None,
    object_store: S3ObjectStore | None = None,
    local_files: dict[str, Path] | None = None,
    timeout_s: int = 300,
    progress: Callable[[float, str], None] = lambda _f, _d: None,
) -> dict:
    """Adapt ``spec`` into ``Timeline`` (+ optional ``CreativeSpec`` overlay) and render deterministically.

    ``local_files`` is an internal helper for unit/integration tests without Postgres,
    mapping an upload UUID string or asset name to a local file path. Production API
    calls always pass ``db`` and ``tenant_id`` and leave ``local_files=None``.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    asset_root = work_dir / "assets"
    asset_root.mkdir(parents=True, exist_ok=True)

    w, h, fps = spec.output.width, spec.output.height, spec.output.fps
    total_ms = spec.effective_duration_ms()
    sr, ch = spec.output.audio_sample_rate, spec.output.audio_channels

    assets: dict[str, Asset] = {}
    items: list = []
    extra_overlays: list[tuple[Path, int, int, int, int, float]] = []

    def ensure_bg_asset() -> str:
        bg_id = "canvas_bg"
        if bg_id not in assets:
            bg_path = asset_root / "canvas_bg.png"
            digest = _write_solid_png(bg_path, w, h, spec.output.background)
            assets[bg_id] = Asset(
                id=bg_id,
                kind="image",
                path=bg_path.name,
                sha256=digest,
                provenance=Provenance(source="procedural", license="generated"),
            )
        return bg_id

    def resolve_media(
        upload_id: uuid.UUID | None, asset_name: str | None, expected_sha: str | None
    ) -> tuple[Path, str, str]:
        if upload_id is not None:
            key = str(upload_id)
            if local_files is not None and key in local_files:
                src = local_files[key]
                dest = asset_root / f"local_{upload_id.hex}{src.suffix or '.bin'}"
                digest = _copy_safe_file(src, dest, expected_sha256=expected_sha)
                return dest, digest, "upload"
            if db is None or tenant_id is None or data_dir is None:
                raise RenderError("upload resolution requires an authenticated tenant database session")
            dest, _row, digest = _stage_upload(
                db, tenant_id, data_dir, upload_id, asset_root, expected_sha256=expected_sha, object_store=object_store
            )
            return dest, digest, "upload"
        if asset_name is not None:
            if local_files is not None and asset_name in local_files:
                src = local_files[asset_name]
                dest = asset_root / f"local_asset_{asset_name}"
                digest = _copy_safe_file(src, dest, expected_sha256=expected_sha)
                return dest, digest, "tenant-library"
            if tenant_id is None or data_dir is None:
                raise RenderError("tenant asset resolution requires tenant context")
            dest, digest = _stage_tenant_asset(
                tenant_id, data_dir, asset_name, asset_root, expected_sha256=expected_sha
            )
            return dest, digest, "tenant-library"
        raise RenderError("clip has no renderable local media source")

    # Separate tracks by role, ordering visual tracks by z_index ascending.
    visual_tracks = sorted(
        [(ti, t) for ti, t in enumerate(spec.tracks) if t.kind in ("video", "image")],
        key=lambda pair: (pair[1].z_index, pair[0]),
    )
    primary_visual_clips: list[VisualClip] = []
    clip_counter = 0

    if visual_tracks:
        primary_ti, primary_track = visual_tracks[0]
        ordered_clips = sorted(enumerate(primary_track.clips), key=lambda pair: pair[1].start_ms)
        cursor = 0
        for ci, clip in ordered_clips:
            if clip.start_ms > cursor:
                primary_visual_clips.append(
                    VisualClip(
                        asset_id=ensure_bg_asset(), start_ms=cursor, duration_ms=clip.start_ms - cursor, motion="none"
                    )
                )
                cursor = clip.start_ms
            dur = clip.effective_duration_ms
            clip_counter += 1
            aid = f"v_{primary_ti}_{ci}_{clip_counter}"
            if isinstance(clip, ImageClipSpec):
                if clip.provider is not None:
                    raise RenderError("provider clips cannot be rendered directly; supply upload_id or solid_color")
                if clip.solid_color is not None:
                    img_path = asset_root / f"{aid}.png"
                    digest = _write_solid_png(img_path, w, h, clip.solid_color)
                    prov = Provenance(source="procedural", license="generated")
                else:
                    src_path, digest, source_name = resolve_media(clip.upload_id, None, clip.sha256)
                    img_path = src_path
                    if clip.fit != "cover":
                        fitted = asset_root / f"{aid}_fit.png"
                        _run(
                            [
                                _ffmpeg(),
                                "-hide_banner",
                                "-y",
                                "-threads",
                                "1",
                                "-i",
                                str(src_path),
                                "-vf",
                                _fit_filter(w, h, clip.fit, spec.output.background),
                                "-frames:v",
                                "1",
                                "-fflags",
                                "+bitexact",
                                "-flags:v",
                                "+bitexact",
                                "-map_metadata",
                                "-1",
                                str(fitted),
                            ],
                            timeout_s,
                        )
                        img_path = fitted
                        digest = _sha256_file(fitted)
                    prov = Provenance(
                        source=source_name,
                        license="user",
                        upload_id=str(clip.upload_id) if clip.upload_id else None,
                    )
                assets[aid] = Asset(id=aid, kind="image", path=img_path.name, sha256=digest, provenance=prov)
                primary_visual_clips.append(
                    VisualClip(asset_id=aid, start_ms=clip.start_ms, duration_ms=dur, motion=clip.motion)
                )
            elif isinstance(clip, VideoClipSpec):
                if clip.provider is not None:
                    raise RenderError("provider clips cannot be rendered directly; supply upload_id or asset_name")
                src_path, digest, source_name = resolve_media(clip.upload_id, clip.asset_name, clip.sha256)
                vid_path = src_path
                if clip.in_ms > 0 or clip.fit != "cover":
                    trimmed = asset_root / f"{aid}_trim.mp4"
                    digest = _trim_video_source(
                        src_path,
                        trimmed,
                        in_ms=clip.in_ms,
                        duration_ms=dur,
                        width=w,
                        height=h,
                        fps=fps,
                        fit=clip.fit,
                        bg_hex=spec.output.background,
                        timeout_s=timeout_s,
                    )
                    vid_path = trimmed
                prov = Provenance(
                    source=source_name,
                    license="user",
                    upload_id=str(clip.upload_id) if clip.upload_id else None,
                )
                assets[aid] = Asset(id=aid, kind="video", path=vid_path.name, sha256=digest, provenance=prov)
                primary_visual_clips.append(
                    VisualClip(asset_id=aid, start_ms=clip.start_ms, duration_ms=dur, motion=clip.motion)
                )
                # Extract embedded audio from video clip unless muted.
                if not primary_track.muted and not clip.muted and _has_audio_stream(src_path):
                    vaid = f"va_{primary_ti}_{ci}_{clip_counter}"
                    wav_path = asset_root / f"{vaid}.wav"
                    wav_digest = _trim_audio_source(
                        src_path,
                        wav_path,
                        in_ms=clip.in_ms,
                        duration_ms=dur,
                        sample_rate=sr,
                        channels=ch,
                        timeout_s=timeout_s,
                    )
                    assets[vaid] = Asset(id=vaid, kind="audio", path=wav_path.name, sha256=wav_digest, provenance=prov)
                    items.append(
                        AudioClip(asset_id=vaid, start_ms=clip.start_ms, duration_ms=dur, gain_db=clip.volume_db)
                    )
            cursor = clip.end_ms
        if cursor < total_ms:
            primary_visual_clips.append(
                VisualClip(asset_id=ensure_bg_asset(), start_ms=cursor, duration_ms=total_ms - cursor, motion="none")
            )
    else:
        primary_visual_clips.append(
            VisualClip(asset_id=ensure_bg_asset(), start_ms=0, duration_ms=total_ms, motion="none")
        )

    items.extend(primary_visual_clips)

    # Secondary visual tracks (higher z_index) become deterministic overlays.
    for sec_ti, sec_track in visual_tracks[1:]:
        for ci, clip in enumerate(sec_track.clips):
            dur = clip.effective_duration_ms
            clip_counter += 1
            ov_base = asset_root / f"ov_{sec_ti}_{ci}_{clip_counter}"
            if isinstance(clip, ImageClipSpec):
                if clip.provider is not None:
                    raise RenderError("provider clips cannot be rendered directly; supply upload_id or solid_color")
                if clip.solid_color is not None:
                    ov_png = ov_base.with_suffix(".png")
                    _write_solid_png(ov_png, w, h, clip.solid_color)
                else:
                    src_path, _, _ = resolve_media(clip.upload_id, None, clip.sha256)
                    ov_png = ov_base.with_suffix(".png")
                    _run(
                        [
                            _ffmpeg(),
                            "-hide_banner",
                            "-y",
                            "-threads",
                            "1",
                            "-i",
                            str(src_path),
                            "-vf",
                            _fit_filter(w, h, clip.fit, spec.output.background),
                            "-frames:v",
                            "1",
                            "-fflags",
                            "+bitexact",
                            "-flags:v",
                            "+bitexact",
                            "-map_metadata",
                            "-1",
                            str(ov_png),
                        ],
                        timeout_s,
                    )
                extra_overlays.append((ov_png, clip.start_ms, clip.end_ms, 0, 0, clip.opacity))
            elif isinstance(clip, VideoClipSpec):
                if clip.provider is not None:
                    raise RenderError("provider clips cannot be rendered directly; supply upload_id or asset_name")
                src_path, _, _ = resolve_media(clip.upload_id, clip.asset_name, clip.sha256)
                ov_mp4 = ov_base.with_suffix(".mp4")
                _trim_video_source(
                    src_path,
                    ov_mp4,
                    in_ms=clip.in_ms,
                    duration_ms=dur,
                    width=w,
                    height=h,
                    fps=fps,
                    fit=clip.fit,
                    bg_hex=spec.output.background,
                    timeout_s=timeout_s,
                )
                extra_overlays.append((ov_mp4, clip.start_ms, clip.end_ms, 0, 0, clip.opacity))

    # Audio, caption, text, and motion tracks.
    motion_clips: list[MotionClipSpec] = []
    for ti, track in enumerate(spec.tracks):
        if track.kind == "audio" and not track.muted:
            for ci, clip in enumerate(track.clips):
                assert isinstance(clip, AudioClipSpec)
                if clip.provider is not None:
                    raise RenderError(
                        "provider audio clips cannot be rendered directly; supply upload_id, tone_hz, or silence"
                    )
                dur = clip.effective_duration_ms
                clip_counter += 1
                aid = f"a_{ti}_{ci}_{clip_counter}"
                wav_path = asset_root / f"{aid}.wav"
                if clip.tone_hz is not None or clip.silence:
                    digest = _generate_audio_wav(
                        wav_path,
                        duration_ms=dur,
                        sample_rate=sr,
                        channels=ch,
                        tone_hz=clip.tone_hz,
                        fade_in_ms=clip.fade_in_ms,
                        fade_out_ms=clip.fade_out_ms,
                        timeout_s=timeout_s,
                    )
                    prov = Provenance(source="procedural", license="generated")
                else:
                    src_path, _, source_name = resolve_media(clip.upload_id, None, clip.sha256)
                    digest = _trim_audio_source(
                        src_path,
                        wav_path,
                        in_ms=clip.in_ms,
                        duration_ms=dur,
                        sample_rate=sr,
                        channels=ch,
                        fade_in_ms=clip.fade_in_ms,
                        fade_out_ms=clip.fade_out_ms,
                        timeout_s=timeout_s,
                    )
                    prov = Provenance(
                        source=source_name,
                        license="user",
                        upload_id=str(clip.upload_id) if clip.upload_id else None,
                    )
                assets[aid] = Asset(id=aid, kind="audio", path=wav_path.name, sha256=digest, provenance=prov)
                items.append(AudioClip(asset_id=aid, start_ms=clip.start_ms, duration_ms=dur, gain_db=clip.gain_db))
        elif track.kind == "caption":
            for clip in track.clips:
                assert isinstance(clip, CaptionClipSpec)
                items.append(
                    Caption(
                        text=clip.text,
                        start_ms=clip.start_ms,
                        duration_ms=clip.effective_duration_ms,
                        words=clip.words,
                    )
                )
        elif track.kind == "text":
            for ci, clip in enumerate(track.clips):
                assert isinstance(clip, TextClipSpec)
                if clip.style is not None:
                    txt_png = asset_root / f"text_{ti}_{ci}.png"
                    ci_img = render_caption_png(clip.text, clip.style, w, h, txt_png)
                    extra_overlays.append((ci_img.path, clip.start_ms, clip.end_ms, ci_img.x, ci_img.y, 1.0))
                else:
                    items.append(
                        Card(
                            role=clip.role,
                            heading=clip.text[:80],
                            lines=clip.lines,
                            footer=clip.footer,
                            start_ms=clip.start_ms,
                            duration_ms=clip.effective_duration_ms,
                        )
                    )
        elif track.kind == "motion":
            for clip in track.clips:
                assert isinstance(clip, MotionClipSpec)
                motion_clips.append(clip)

    # Transitions that sit on primary visual clip boundaries map directly to CutFx.
    visual_starts = {vc.start_ms for vc in primary_visual_clips[1:]}
    cuts = [
        CutFx(at_ms=tr.at_ms, name=tr.name, duration_ms=tr.duration_ms)
        for tr in spec.transitions
        if tr.at_ms in visual_starts
    ]

    tl = Timeline(
        width=w,
        height=h,
        fps=fps,
        duration_ms=total_ms,
        assets=list(assets.values()),
        items=items,
        caption_style=spec.caption_style or CaptionStyle(),
        cuts=cuts,
        caption_preset=spec.caption_preset,
    )
    (work_dir / "timeline.json").write_text(tl.model_dump_json(indent=2), encoding="utf-8")

    # Adapt motion clips via CreativeSpec -> compile_scene -> render_scene -> creative_overlay.
    creative_overlay: Path | None = None
    if motion_clips:
        creative, combined_vars = build_combined_motion_spec(spec, motion_clips)
        pins = image_refs(creative)
        resolved_images: dict[str, bytes] = {}
        for asset_id_str, digest in pins.items():
            img_path, _, _ = resolve_media(uuid.UUID(asset_id_str), None, digest)
            resolved_images[asset_id_str] = img_path.read_bytes()
        try:
            scene = compile_scene(
                creative,
                combined_vars,
                resolved_images=resolved_images or None,
                transparent_motion=True,
            )
            overlay_mov = asset_root / "motion_overlay.mov"
            render_scene(scene, overlay_mov, timeout_s=timeout_s)
            creative_overlay = overlay_mov
        except (ValueError, GraphicsRenderError) as exc:
            raise RenderError(f"motion clip rendering failed: {exc}") from exc

    base_mp4 = work_dir / "composited.mp4"
    render(
        tl,
        asset_root,
        work_dir / "ffmpeg",
        base_mp4,
        timeout_s=timeout_s,
        progress=progress,
        creative_overlay=creative_overlay,
        deterministic=True,
        audio_sample_rate=sr,
        audio_channels=ch,
    )

    final_mp4 = (
        _apply_extra_overlays(
            base_mp4,
            extra_overlays,
            work_dir / "composited_overlaid.mp4",
            fps=fps,
            audio_sample_rate=sr,
            audio_channels=ch,
            timeout_s=timeout_s,
        )
        if extra_overlays
        else base_mp4
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    _transcode_format(final_mp4, out_path, spec.output.format, fps=fps, timeout_s=timeout_s)

    if spec.output.format == "mp4":
        verified = verify_output(out_path, tl)
    else:
        info = probe(out_path)
        verified = {
            "width": w,
            "height": h,
            "duration_ms": round(float(info["format"]["duration"]) * 1000),
            "size_bytes": out_path.stat().st_size,
        }

    return {
        **verified,
        "format": spec.output.format,
        "fps": fps,
        "seed": spec.seed,
        "sha256": _sha256_file(out_path),
        "timeline_path": str(work_dir / "timeline.json"),
    }


def extract_frame_png(video_path: Path, t: float, *, timeout_s: int = 30) -> bytes:
    """Extract one deterministic PNG frame at timestamp ``t`` (seconds) from a rendered video."""
    try:
        proc = run_bounded(
            [
                _ffmpeg(),
                "-v",
                "error",
                "-nostdin",
                "-threads",
                "1",
                "-protocol_whitelist",
                "file",
                "-ss",
                f"{max(0.0, t):.6f}",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-fflags",
                "+bitexact",
                "-flags:v",
                "+bitexact",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "pipe:1",
            ],
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired as exc:
        raise RenderError(f"preview frame extraction timed out after {timeout_s}s") from exc
    except OutputLimitExceeded as exc:
        raise RenderError(f"preview frame {exc.stream} exceeded {exc.limit_bytes} byte limit") from exc
    if proc.returncode != 0 or not proc.stdout:
        raise RenderError(proc.stderr.decode(errors="replace")[-1000:] or "could not extract preview frame")
    return proc.stdout


def render_preview_frame_png(
    spec: RenderSpec,
    t: float,
    *,
    db: Session | None = None,
    tenant_id: uuid.UUID | None = None,
    data_dir: Path | None = None,
    object_store: S3ObjectStore | None = None,
    timeout_s: int = 60,
) -> bytes:
    """Render a deterministic single-frame preview PNG at timestamp ``t`` (seconds) directly from ``spec``."""
    w, h = spec.output.width, spec.output.height
    t_ms = round(max(0.0, t) * 1000)
    canvas = Image.new("RGBA", (w, h), _hex_rgba(spec.output.background))

    with tempfile.TemporaryDirectory(prefix="render-frame-") as tmp:
        tmp_dir = Path(tmp)
        visual_tracks = sorted(
            [(ti, tr) for ti, tr in enumerate(spec.tracks) if tr.kind in ("video", "image")],
            key=lambda pair: (pair[1].z_index, pair[0]),
        )
        for _ti, track in visual_tracks:
            for clip in track.clips:
                if not (
                    clip.start_ms <= t_ms < clip.end_ms
                    or (t_ms == clip.end_ms and t_ms == spec.effective_duration_ms())
                ):
                    continue
                layer_img: Image.Image | None = None
                if isinstance(clip, ImageClipSpec):
                    if clip.solid_color is not None:
                        layer_img = Image.new("RGBA", (w, h), _hex_rgba(clip.solid_color))
                    elif (
                        clip.upload_id is not None and db is not None and tenant_id is not None and data_dir is not None
                    ):
                        staged, _, _ = _stage_upload(
                            db,
                            tenant_id,
                            data_dir,
                            clip.upload_id,
                            tmp_dir,
                            expected_sha256=clip.sha256,
                            object_store=object_store,
                        )
                        with Image.open(staged) as src_im:
                            layer_img = src_im.convert("RGBA").resize((w, h), Image.Resampling.LANCZOS)
                elif isinstance(clip, VideoClipSpec):
                    src_path: Path | None = None
                    if clip.upload_id is not None and db is not None and tenant_id is not None and data_dir is not None:
                        src_path, _, _ = _stage_upload(
                            db,
                            tenant_id,
                            data_dir,
                            clip.upload_id,
                            tmp_dir,
                            expected_sha256=clip.sha256,
                            object_store=object_store,
                        )
                    elif clip.asset_name is not None and tenant_id is not None and data_dir is not None:
                        src_path, _ = _stage_tenant_asset(
                            tenant_id, data_dir, clip.asset_name, tmp_dir, expected_sha256=clip.sha256
                        )
                    if src_path is not None:
                        src_t = (clip.in_ms + max(0, t_ms - clip.start_ms)) / 1000
                        frame_bytes = extract_frame_png(src_path, src_t, timeout_s=timeout_s)
                        with Image.open(io.BytesIO(frame_bytes)) as src_im:
                            layer_img = src_im.convert("RGBA").resize((w, h), Image.Resampling.LANCZOS)
                if layer_img is not None:
                    if clip.opacity < 1.0:
                        factor = clip.opacity
                        alpha = layer_img.getchannel("A").point(lambda p, f=factor: round(p * f))
                        layer_img.putalpha(alpha)
                    canvas = Image.alpha_composite(canvas, layer_img)

        cap_style = spec.caption_style or CaptionStyle()
        for ti, track in enumerate(spec.tracks):
            if track.kind == "caption":
                for ci, clip in enumerate(track.clips):
                    assert isinstance(clip, CaptionClipSpec)
                    if clip.start_ms <= t_ms < clip.end_ms:
                        ci_img = render_caption_png(clip.text, cap_style, w, h, tmp_dir / f"cap_{ti}_{ci}.png")
                        with Image.open(ci_img.path) as ov:
                            canvas.alpha_composite(ov.convert("RGBA"), (ci_img.x, ci_img.y))
            elif track.kind == "text":
                for ci, clip in enumerate(track.clips):
                    assert isinstance(clip, TextClipSpec)
                    if clip.start_ms <= t_ms < clip.end_ms:
                        if clip.style is not None:
                            ci_img = render_caption_png(clip.text, clip.style, w, h, tmp_dir / f"txt_{ti}_{ci}.png")
                        else:
                            card = Card(
                                role=clip.role,
                                heading=clip.text[:80],
                                lines=clip.lines,
                                footer=clip.footer,
                                start_ms=clip.start_ms,
                                duration_ms=clip.effective_duration_ms,
                            )
                            ci_img = render_card_png(card, w, h, tmp_dir / f"card_{ti}_{ci}.png")
                        with Image.open(ci_img.path) as ov:
                            canvas.alpha_composite(ov.convert("RGBA"), (ci_img.x, ci_img.y))

        buf = io.BytesIO()
        canvas.convert("RGB").save(buf, format="PNG", compress_level=6)
        return buf.getvalue()


def run(ctx: Context) -> dict:
    """Execute a queued declarative timeline render job on the fenced Studio worker."""
    ctx.stage("validate", 0.02, "validating render specification")
    raw_spec = ctx.options.get("spec")
    if not isinstance(raw_spec, dict):
        raise RenderError("missing render spec in job options")
    spec = RenderSpec.model_validate(raw_spec)
    duration_ms = spec.effective_duration_ms()
    reservation_ms = max(1, duration_ms)
    if duration_ms > ctx.max_output_ms or reservation_ms != ctx.options.get(RESERVED_RENDER_MS):
        raise RenderError("render no longer fits the reserved duration")

    file_name = OUTPUT_FILES[spec.output.format]
    output = ctx.dir / file_name
    work = ctx.dir / "work"
    store = from_settings(ctx.settings) if ctx.settings.storage_backend == "s3" else None

    ctx.stage("render", 0.1, "compositing multi-track timeline")
    with session_scope() as db:
        summary = render_spec_sync(
            spec,
            output,
            work,
            db=db,
            tenant_id=ctx.job.tenant_id,
            data_dir=ctx.settings.data_dir,
            object_store=store,
            timeout_s=ctx.timeout,
            progress=lambda f, d: ctx.on_progress(0.1 + 0.8 * f, d),
        )

    ctx.stage("publish", 0.95, "saving verified output")
    charges = [meter.charge("renders", 1)]
    result = {
        "kind": TIMELINE_RENDER_KIND,
        "schema_version": spec.schema_version,
        "file": file_name,
        "format": spec.output.format,
        "sha256": summary["sha256"],
        "width": summary["width"],
        "height": summary["height"],
        "fps": spec.output.fps,
        "seed": spec.seed,
        "duration_ms": summary["duration_ms"],
        "quota_duration_ms": reservation_ms,
        "size_bytes": summary["size_bytes"],
        "charged": charges,
    }

    timeline_src = work / "timeline.json"
    try:
        with session_scope() as db:
            job = db.scalar(
                select(Job).where(Job.id == ctx.job.id, Job.tenant_id == ctx.job.tenant_id).with_for_update()
            )
            if (
                job is None
                or job.status != JobStatus.RUNNING
                or job.attempts != ctx.job.attempts
                or job.cancel_requested
            ):
                raise Cancelled("publish")
            dest_dir = job_dir(ctx.settings.data_dir, job.tenant_id, job.id)
            dest_dir.mkdir(parents=True, exist_ok=True)
            destination = dest_dir / file_name
            if ctx.settings.storage_backend == "s3":
                try:
                    s3 = from_settings(ctx.settings)
                    s3.put_file(object_key(job.tenant_id, job.id, file_name), output, DOWNLOADABLE[file_name])
                    if timeline_src.is_file():
                        s3.put_file(
                            object_key(job.tenant_id, job.id, "timeline.json"),
                            timeline_src,
                            DOWNLOADABLE["timeline.json"],
                        )
                except Exception as exc:
                    raise OSError("timeline render storage is unavailable") from exc
            output.replace(destination)
            if timeline_src.is_file():
                timeline_src.replace(dest_dir / "timeline.json")
            serve_asset_id: uuid.UUID | None = None
            try:
                from video_studio.serve_api import register_serve_asset

                serve_row = register_serve_asset(
                    db,
                    ctx.settings,
                    tenant_id=job.tenant_id,
                    source_path=destination,
                    filename=file_name,
                    kind="render",
                    job_id=job.id,
                )
                serve_asset_id = serve_row.id
                result["serve_asset_id"] = str(serve_row.id)
            except Exception:
                log.warning("render %s: failed to register durable serve asset", job.id, exc_info=True)

            if spec.output.destinations:
                from video_studio.db import DestinationDelivery
                from video_studio.destinations import execute_delivery

                delivery_summaries: list[dict[str, Any]] = []
                for ref in spec.output.destinations:
                    d_row = DestinationDelivery(
                        tenant_id=job.tenant_id,
                        destination_id=ref.destination_id,
                        job_id=job.id,
                        serve_asset_id=serve_asset_id,
                        source_file=file_name,
                        remote_key=ref.path,
                        status="pending",
                    )
                    db.add(d_row)
                    db.flush()
                    execute_delivery(db, ctx.settings, d_row, destination, explicit_path=ref.path)
                    delivery_summaries.append(
                        {
                            "delivery_id": str(d_row.id),
                            "destination_id": str(d_row.destination_id),
                            "status": d_row.status,
                            "attempts": d_row.attempts,
                            "remote_key": d_row.remote_key,
                            "remote_url": d_row.remote_url,
                            "last_error": d_row.last_error,
                        }
                    )
                result["destinations"] = delivery_summaries

            meter.record(db, job.tenant_id, charges, job.id, None)
            job.status, job.result, job.finished_at = JobStatus.SUCCEEDED, result, utcnow()
            job.progress, job.stage, job.detail, job.error = 1.0, None, "done", None
    except SQLAlchemyError as exc:
        raise OSError("timeline render could not be committed") from exc
    return result
