"""Beat-synced motion engine built on librosa (ISC) and FFmpeg.

Analyzes an audio file for tempo, beat times, onset strength, and structural sections,
then renders beat-synced edits (`beat_cut` or `beat_pulse_captions`) via FFmpeg.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from video_studio.motion.base import MotionResult, MotionSpecError

TEMPLATES = ("beat_cut", "beat_pulse_captions")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp"})
MAX_DOWNLOAD_BYTES = 256 * 1024 * 1024
DEFAULT_TIMEOUT_S = 300
DEFAULT_WIDTH = 1080
DEFAULT_HEIGHT = 1920
DEFAULT_FPS = 30.0
FONT_PATH = Path(__file__).resolve().parents[2] / "assets" / "fonts" / "DejaVuSans-Bold.ttf"

_COMMON_KEYS = frozenset(
    {
        "template",
        "audio",
        "clips",
        "cut_every_n_beats",
        "start_beat",
        "width",
        "height",
        "fps",
        "duration_s",
        "fit",
        "loop_clips",
    }
)
_CAPTION_KEYS = _COMMON_KEYS | frozenset(
    {
        "captions",
        "pulse_scale",
        "font_size",
        "bg_color",
        "text_color",
        "accent_color",
    }
)


def _ffmpeg() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("ffmpeg is not installed or not on PATH")
    return path


def _ffprobe() -> str:
    path = shutil.which("ffprobe")
    if not path:
        raise RuntimeError("ffprobe is not installed or not on PATH")
    return path


def _parse_fps(raw: str | None) -> float:
    if not raw:
        return 0.0
    if "/" in raw:
        num, _, den = raw.partition("/")
        try:
            n, d = float(num), float(den)
            return round(n / d, 4) if d else 0.0
        except ValueError:
            return 0.0
    try:
        return round(float(raw), 4)
    except ValueError:
        return 0.0


def probe_media(path: Path) -> dict[str, Any]:
    """Run ffprobe on a media file and return normalized stream/container facts."""
    cmd = [
        _ffprobe(),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {proc.stderr[-500:]}")
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration_s = float(fmt.get("duration") or (video or {}).get("duration") or (audio or {}).get("duration") or 0.0)
    return {
        "path": str(path),
        "duration_s": round(duration_s, 4),
        "width": int(video["width"]) if video and video.get("width") else 0,
        "height": int(video["height"]) if video and video.get("height") else 0,
        "fps": _parse_fps((video or {}).get("avg_frame_rate") or (video or {}).get("r_frame_rate")),
        "has_video": video is not None,
        "has_audio": audio is not None,
        "video_codec": (video or {}).get("codec_name"),
        "audio_codec": (audio or {}).get("codec_name"),
        "size_bytes": path.stat().st_size if path.is_file() else 0,
    }


def _decode_to_wav(audio_path: Path, wav_path: Path, sr: int = 22050, timeout_s: int = 120) -> None:
    """Decode any audio/video container to mono PCM16 WAV via ffmpeg."""
    cmd = [
        _ffmpeg(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-protocol_whitelist",
        "file",
        "-i",
        str(audio_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sr),
        "-c:a",
        "pcm_s16le",
        str(wav_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=timeout_s, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg could not decode audio {audio_path}: {proc.stderr.decode(errors='replace')[-500:]}")


def analyze_audio(
    audio_path: Path | str,
    *,
    sr: int = 22050,
    hop_length: int = 512,
    max_onset_points: int = 300,
) -> dict[str, Any]:
    """Analyze an audio file using librosa and return tempo, beats, onset strength, and sections."""
    path = Path(audio_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"audio file not found: {path}")
    if importlib.util.find_spec("librosa") is None:
        raise RuntimeError("librosa is not installed; install with: uv sync --extra beats")

    import librosa

    with tempfile.TemporaryDirectory(prefix="vs-beats-analyze-") as tmpdir:
        wav_path = Path(tmpdir) / "mono.wav"
        _decode_to_wav(path, wav_path, sr=sr)
        y, loaded_sr = librosa.load(str(wav_path), sr=sr, mono=True)

    duration_s = round(float(librosa.get_duration(y=y, sr=loaded_sr)), 4)
    if y.size == 0 or duration_s <= 0.0:
        return {
            "duration_s": 0.0,
            "sample_rate": int(loaded_sr),
            "tempo_bpm": 0.0,
            "beat_count": 0,
            "beat_times": [],
            "onset_strength": {"mean": 0.0, "max": 0.0, "per_beat": [], "times": [], "values": []},
            "sections": [],
        }

    onset_env = librosa.onset.onset_strength(y=y, sr=loaded_sr, hop_length=hop_length)
    peak = float(np.max(onset_env)) if onset_env.size else 0.0
    norm_env = (onset_env / peak) if peak > 0.0 else np.zeros_like(onset_env)

    if peak > 0.0:
        tempo_raw, beat_frames = librosa.beat.beat_track(
            onset_envelope=onset_env,
            sr=loaded_sr,
            hop_length=hop_length,
        )
        tempo_arr = np.asarray(tempo_raw, dtype=float).reshape(-1)
        tempo_bpm = round(float(tempo_arr[0]) if tempo_arr.size else 0.0, 2)
        raw_times = librosa.frames_to_time(beat_frames, sr=loaded_sr, hop_length=hop_length)
        beat_times: list[float] = []
        per_beat: list[float] = []
        for frame_idx, t in zip(beat_frames, raw_times, strict=False):
            t_val = round(float(t), 4)
            if 0.0 <= t_val <= duration_s:
                beat_times.append(t_val)
                idx = int(frame_idx)
                strength = float(norm_env[idx]) if 0 <= idx < norm_env.size else 0.0
                per_beat.append(round(strength, 4))
    else:
        tempo_bpm = 0.0
        beat_times = []
        per_beat = []

    env_times = librosa.frames_to_time(np.arange(norm_env.size), sr=loaded_sr, hop_length=hop_length)
    if norm_env.size > max_onset_points and max_onset_points > 0:
        indices = np.linspace(0, norm_env.size - 1, max_onset_points, dtype=int)
        curve_times = [round(float(env_times[i]), 4) for i in indices]
        curve_values = [round(float(norm_env[i]), 4) for i in indices]
    else:
        curve_times = [round(float(t), 4) for t in env_times]
        curve_values = [round(float(v), 4) for v in norm_env]

    sections = _detect_sections(librosa, y, loaded_sr, hop_length, duration_s)

    return {
        "duration_s": duration_s,
        "sample_rate": int(loaded_sr),
        "tempo_bpm": tempo_bpm,
        "beat_count": len(beat_times),
        "beat_times": beat_times,
        "onset_strength": {
            "mean": round(float(np.mean(norm_env)) if norm_env.size else 0.0, 4),
            "max": round(float(np.max(norm_env)) if norm_env.size else 0.0, 4),
            "per_beat": per_beat,
            "times": curve_times,
            "values": curve_values,
        },
        "sections": sections,
    }


def _detect_sections(librosa: Any, y: np.ndarray, sr: int, hop_length: int, duration_s: float) -> list[dict[str, Any]]:
    """Estimate structural audio sections using librosa agglomerative clustering on MFCCs."""
    rms = librosa.feature.rms(y=y, hop_length=hop_length)[0]
    rms_peak = float(np.max(rms)) if rms.size else 0.0
    norm_rms = (rms / rms_peak) if rms_peak > 0.0 else np.zeros_like(rms)
    rms_times = librosa.frames_to_time(np.arange(norm_rms.size), sr=sr, hop_length=hop_length)

    bound_times = [0.0, duration_s]
    if duration_s >= 3.0 and rms.size >= 16 and rms_peak > 0.0:
        mfcc = librosa.feature.mfcc(y=y, sr=sr, n_mfcc=12, hop_length=hop_length)
        target_k = max(2, min(8, int(round(duration_s / 6.0)) or 2))
        k = min(target_k, max(1, mfcc.shape[1] // 8))
        if k >= 2:
            try:
                bounds = librosa.segment.agglomerative(mfcc, k)
                raw = librosa.frames_to_time(bounds, sr=sr, hop_length=hop_length)
                pts = [0.0]
                for t in sorted(float(x) for x in raw):
                    if t - pts[-1] >= 0.5 and duration_s - t >= 0.5:
                        pts.append(round(t, 4))
                pts.append(duration_s)
                bound_times = pts
            except Exception:
                bound_times = [0.0, duration_s]

    sections: list[dict[str, Any]] = []
    for idx, (start_s, end_s) in enumerate(zip(bound_times[:-1], bound_times[1:], strict=True)):
        mask = (rms_times >= start_s) & (rms_times <= end_s)
        mean_energy = round(float(np.mean(norm_rms[mask])) if np.any(mask) else 0.0, 4)
        sections.append(
            {
                "index": idx,
                "start_s": round(start_s, 4),
                "end_s": round(end_s, 4),
                "duration_s": round(max(0.0, end_s - start_s), 4),
                "mean_energy": mean_energy,
            }
        )
    return sections


def compute_beat_cuts(
    beat_times: list[float],
    duration_s: float,
    *,
    cut_every_n_beats: int = 1,
    start_beat: int = 0,
    fps: float = DEFAULT_FPS,
) -> list[tuple[int, int]]:
    """Compute contiguous `(start_frame, end_frame)` segments anchored to detected beats."""
    total_frames = max(1, round(duration_s * fps))
    selected = beat_times[start_beat::cut_every_n_beats]
    min_frames = max(2, round(0.08 * fps))

    boundaries = [0]
    for t in selected:
        frame = round(t * fps)
        if frame - boundaries[-1] >= min_frames and total_frames - frame >= min_frames:
            boundaries.append(frame)
    boundaries.append(total_frames)
    return list(zip(boundaries[:-1], boundaries[1:], strict=True))


def _resolve_asset(ref: str, workdir: Path, label: str) -> Path:
    """Resolve a local path or public HTTPS URL into a readable local file."""
    if ref.startswith(("https://", "http://")):
        import httpx

        from video_studio.providers import netguard

        netguard.require_public_https(ref)
        parts = urlsplit(ref)
        suffix = Path(parts.path).suffix.lower() or ".bin"
        if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
            suffix = ".bin"
        digest = hashlib.sha256(ref.encode()).hexdigest()[:12]
        dest = workdir / f"{label}_{digest}{suffix}"
        if dest.is_file():
            return dest
        with httpx.Client(timeout=60.0, follow_redirects=False) as client:
            with client.stream("GET", ref) as resp:
                if resp.status_code != 200:
                    raise RuntimeError(f"failed to download {label} (HTTP {resp.status_code})")
                total = 0
                with dest.open("wb") as handle:
                    for chunk in resp.iter_bytes(65536):
                        total += len(chunk)
                        if total > MAX_DOWNLOAD_BYTES:
                            raise RuntimeError(f"{label} exceeds maximum download size")
                        handle.write(chunk)
        return dest

    path = Path(ref).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"{label} file not found: {path}")
    return path


def _scale_filter(width: int, height: int, fit: str, fps: float) -> str:
    if fit == "contain":
        return (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps={fps:g},format=yuv420p"
        )
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1,fps={fps:g},format=yuv420p"
    )


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _lerp_rgb(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        round(a[0] + (b[0] - a[0]) * t),
        round(a[1] + (b[1] - a[1]) * t),
        round(a[2] + (b[2] - a[2]) * t),
    )


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    px = max(12, int(size))
    if FONT_PATH.is_file():
        try:
            return ImageFont.truetype(str(FONT_PATH), px)
        except OSError:
            pass
    return ImageFont.load_default()


def _normalize_captions(
    raw_captions: list[Any],
    beat_times: list[float],
    duration_s: float,
    cut_every_n_beats: int,
    start_beat: int,
) -> list[dict[str, Any]]:
    """Resolve caption specs into timed `{text, start_s, end_s}` windows."""
    if not raw_captions:
        return []
    selected_beats = [t for t in beat_times[start_beat::cut_every_n_beats] if 0.0 <= t < duration_s]
    n = len(raw_captions)
    resolved: list[dict[str, Any]] = []

    for idx, item in enumerate(raw_captions):
        if isinstance(item, str):
            text = item.strip()
            start_s = None
            end_s = None
            beat_idx = None
        else:
            text = str(item["text"]).strip()
            start_s = float(item["start_s"]) if item.get("start_s") is not None else None
            end_s = float(item["end_s"]) if item.get("end_s") is not None else None
            beat_idx = int(item["beat"]) if item.get("beat") is not None else None

        if beat_idx is not None:
            if beat_idx < len(beat_times):
                start_s = beat_times[beat_idx]
            else:
                start_s = (idx / n) * duration_s
            if end_s is None:
                next_beat = beat_idx + cut_every_n_beats
                end_s = beat_times[next_beat] if next_beat < len(beat_times) else duration_s
        elif start_s is None:
            if selected_beats and idx < len(selected_beats):
                start_s = 0.0 if idx == 0 else selected_beats[idx]
                end_s = selected_beats[idx + 1] if idx + 1 < len(selected_beats) else duration_s
            else:
                slot = duration_s / n
                start_s = idx * slot
                end_s = (idx + 1) * slot
        elif end_s is None:
            end_s = duration_s if idx + 1 == n else min(duration_s, start_s + max(0.5, duration_s / n))

        resolved.append(
            {
                "text": text,
                "start_s": round(max(0.0, min(duration_s, start_s)), 4),
                "end_s": round(max(0.0, min(duration_s, max(start_s + 0.05, end_s))), 4),
            }
        )
    return resolved


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    for word in words[1:]:
        candidate = f"{cur} {word}"
        box = draw.textbbox((0, 0), candidate, font=font)
        if (box[2] - box[0]) <= max_width:
            cur = candidate
        else:
            lines.append(cur)
            cur = word
    lines.append(cur)
    return lines


def _pulse_at(t: float, beat_times: list[float], beat_strengths: list[float], decay_s: float = 0.14) -> float:
    """Compute a smooth [0, 1] beat pulse intensity at time `t`."""
    best = 0.0
    for bt, strength in zip(beat_times, beat_strengths, strict=False):
        dt = t - bt
        if 0.0 <= dt <= decay_s * 4.0:
            weight = 0.45 + 0.55 * max(0.0, min(1.0, strength))
            val = math.exp(-dt / decay_s) * weight
            if val > best:
                best = val
    return min(1.0, best)


def _render_caption_overlay_rgba(
    *,
    width: int,
    band_height: int,
    fps: float,
    total_frames: int,
    captions: list[dict[str, Any]],
    beat_times: list[float],
    beat_strengths: list[float],
    pulse_scale: float,
    font_size: int,
    text_color: str,
    accent_color: str,
    out_mov: Path,
) -> None:
    """Render an RGBA caption overlay clip (qtrle/png-in-mov) that pulses in sync with beats."""
    base_rgb = _hex_to_rgb(text_color)
    accent_rgb = _hex_to_rgb(accent_color)
    font_cache: dict[int, Any] = {}
    empty_frame = bytes(width * band_height * 4)

    cmd = [
        _ffmpeg(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgba",
        "-s",
        f"{width}x{band_height}",
        "-r",
        f"{fps:g}",
        "-i",
        "pipe:0",
        "-c:v",
        "qtrle",
        "-pix_fmt",
        "argb",
        str(out_mov),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for frame_idx in range(total_frames):
            t = frame_idx / fps
            active = next((c for c in captions if c["start_s"] <= t < c["end_s"]), None)
            if active is None or not active["text"]:
                proc.stdin.write(empty_frame)
                continue

            pulse = _pulse_at(t, beat_times, beat_strengths)
            scale = 1.0 + (pulse_scale - 1.0) * pulse
            cur_size = max(12, round(font_size * scale))
            if cur_size not in font_cache:
                font_cache[cur_size] = _load_font(cur_size)
            font = font_cache[cur_size]

            img = Image.new("RGBA", (width, band_height), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            lines = _wrap_text(draw, active["text"], font, int(width * 0.84))
            line_h = round(cur_size * 1.22)
            total_h = line_h * len(lines)
            y = max(8, (band_height - total_h) // 2)
            fill_rgb = _lerp_rgb(base_rgb, accent_rgb, pulse)

            # Subtle translucent pill backdrop behind caption block for legibility.
            pad_x, pad_y = round(cur_size * 0.45), round(cur_size * 0.25)
            max_line_w = 0
            for line in lines:
                box = draw.textbbox((0, 0), line, font=font)
                max_line_w = max(max_line_w, box[2] - box[0])
            pill_w = min(width - 24, max_line_w + pad_x * 2)
            pill_x0 = (width - pill_w) // 2
            pill_y0 = max(4, y - pad_y)
            pill_y1 = min(band_height - 4, y + total_h + pad_y)
            pill_alpha = round(140 + 55 * pulse)
            draw.rounded_rectangle(
                [pill_x0, pill_y0, pill_x0 + pill_w, pill_y1],
                radius=round(cur_size * 0.35),
                fill=(10, 14, 24, pill_alpha),
                outline=(*accent_rgb, round(120 + 135 * pulse)),
                width=max(2, round(3 + 3 * pulse)),
            )

            stroke_w = max(2, round(cur_size * 0.06))
            for line in lines:
                box = draw.textbbox((0, 0), line, font=font)
                line_w = box[2] - box[0]
                x = (width - line_w) // 2
                draw.text(
                    (x, y),
                    line,
                    font=font,
                    fill=(*fill_rgb, 255),
                    stroke_width=stroke_w,
                    stroke_fill=(0, 0, 0, 230),
                )
                y += line_h
            proc.stdin.write(img.tobytes())
        proc.stdin.close()
        stderr = proc.stderr.read() if proc.stderr else b""
        code = proc.wait(timeout=DEFAULT_TIMEOUT_S)
        if code != 0:
            raise RuntimeError(f"caption overlay encode failed: {stderr.decode(errors='replace')[-500:]}")
    except Exception:
        proc.kill()
        proc.wait()
        raise


def _render_beat_cut_video(
    *,
    clip_paths: list[Path],
    segments: list[tuple[int, int]],
    width: int,
    height: int,
    fps: float,
    fit: str,
    loop_clips: bool,
    out_video: Path,
) -> None:
    """Assemble video-only beat-cut track from `clip_paths` using FFmpeg."""
    unique_clips: list[Path] = []
    clip_index_map: dict[Path, int] = {}
    for p in clip_paths:
        resolved = p.resolve()
        if resolved not in clip_index_map:
            clip_index_map[resolved] = len(unique_clips)
            unique_clips.append(resolved)

    segment_clip_indices = [clip_index_map[clip_paths[i % len(clip_paths)].resolve()] for i in range(len(segments))]
    uses_per_input = [0] * len(unique_clips)
    for ci in segment_clip_indices:
        uses_per_input[ci] += 1

    cmd = [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y"]
    for clip in unique_clips:
        cmd += ["-protocol_whitelist", "file"]
        if clip.suffix.lower() in IMAGE_SUFFIXES:
            cmd += ["-loop", "1", "-i", str(clip)]
        else:
            if loop_clips:
                cmd += ["-stream_loop", "-1"]
            cmd += ["-i", str(clip)]

    scale_expr = _scale_filter(width, height, fit, fps)
    filter_parts: list[str] = []
    split_cursors = [0] * len(unique_clips)

    for idx, count in enumerate(uses_per_input):
        if count == 0:
            continue
        if count == 1:
            filter_parts.append(f"[{idx}:v]{scale_expr}[in{idx}_0]")
        else:
            labels = "".join(f"[in{idx}_{j}]" for j in range(count))
            filter_parts.append(f"[{idx}:v]{scale_expr},split={count}{labels}")

    seg_labels: list[str] = []
    for seg_i, ((f_start, f_end), ci) in enumerate(zip(segments, segment_clip_indices, strict=True)):
        n_frames = max(1, f_end - f_start)
        slot = split_cursors[ci]
        split_cursors[ci] += 1
        out_label = f"[seg{seg_i}]"
        filter_parts.append(f"[in{ci}_{slot}]trim=start_frame=0:end_frame={n_frames},setpts=PTS-STARTPTS{out_label}")
        seg_labels.append(out_label)

    if len(seg_labels) == 1:
        filter_parts.append(f"{seg_labels[0]}format=yuv420p[vout]")
    else:
        filter_parts.append(f"{''.join(seg_labels)}concat=n={len(seg_labels)}:v=1:a=0,format=yuv420p[vout]")

    cmd += [
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "[vout]",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-r",
        f"{fps:g}",
        str(out_video),
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=DEFAULT_TIMEOUT_S, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg beat_cut assembly failed: {proc.stderr.decode(errors='replace')[-1000:]}")


class Engine:
    """Motion engine `beats`: librosa audio analysis + FFmpeg beat-synced assembly."""

    name = "beats"
    summary = "Beat-synced video cuts and beat-pulsing captions analyzed with librosa"
    license = "ISC"

    def available(self) -> tuple[bool, str]:
        if importlib.util.find_spec("librosa") is None:
            return False, "librosa is not installed; install with: uv sync --extra beats"
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            return False, "ffmpeg and ffprobe are required on PATH"
        return True, ""

    def templates(self) -> list[dict[str, Any]]:
        common_props: dict[str, Any] = {
            "audio": {"type": "string", "minLength": 1, "description": "Audio file path, URL, or upload/asset ref"},
            "cut_every_n_beats": {"type": "integer", "minimum": 1, "maximum": 64, "default": 1},
            "start_beat": {"type": "integer", "minimum": 0, "maximum": 10000, "default": 0},
            "width": {"type": "integer", "minimum": 160, "maximum": 3840, "default": DEFAULT_WIDTH},
            "height": {"type": "integer", "minimum": 160, "maximum": 3840, "default": DEFAULT_HEIGHT},
            "fps": {"type": "number", "minimum": 12, "maximum": 120, "default": DEFAULT_FPS},
            "duration_s": {"type": "number", "minimum": 0.25, "maximum": 600},
            "fit": {"type": "string", "enum": ["cover", "contain"], "default": "cover"},
            "loop_clips": {"type": "boolean", "default": True},
        }
        return [
            {
                "id": "beat_cut",
                "summary": "Cut across input video/image clips on detected musical beats",
                "params": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["template", "audio", "clips"],
                    "properties": {
                        "template": {"const": "beat_cut"},
                        **common_props,
                        "clips": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 64,
                            "items": {"type": "string", "minLength": 1},
                            "description": "Ordered video/image clip paths, URLs, or asset refs cycled on beats",
                        },
                    },
                },
            },
            {
                "id": "beat_pulse_captions",
                "summary": "Render beat-pulsing captions over beat-cut clips or a solid background",
                "params": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["template", "audio", "captions"],
                    "properties": {
                        "template": {"const": "beat_pulse_captions"},
                        **common_props,
                        "clips": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 64,
                            "items": {"type": "string", "minLength": 1},
                        },
                        "captions": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 200,
                            "items": {
                                "oneOf": [
                                    {"type": "string", "minLength": 1, "maxLength": 200},
                                    {
                                        "type": "object",
                                        "required": ["text"],
                                        "additionalProperties": False,
                                        "properties": {
                                            "text": {"type": "string", "minLength": 1, "maxLength": 200},
                                            "start_s": {"type": "number", "minimum": 0},
                                            "end_s": {"type": "number", "exclusiveMinimum": 0},
                                            "beat": {"type": "integer", "minimum": 0},
                                        },
                                    },
                                ]
                            },
                        },
                        "pulse_scale": {"type": "number", "minimum": 1.0, "maximum": 1.6, "default": 1.15},
                        "font_size": {"type": "integer", "minimum": 16, "maximum": 240, "default": 76},
                        "bg_color": {"type": "string", "pattern": r"^#[0-9a-fA-F]{6}$", "default": "#0f172a"},
                        "text_color": {"type": "string", "pattern": r"^#[0-9a-fA-F]{6}$", "default": "#ffffff"},
                        "accent_color": {"type": "string", "pattern": r"^#[0-9a-fA-F]{6}$", "default": "#facc15"},
                    },
                },
            },
        ]

    def validate(self, spec: dict[str, Any]) -> None:
        errors: list[dict[str, str]] = []
        if not isinstance(spec, dict):
            raise MotionSpecError([{"path": "/", "message": "spec must be a JSON object"}])

        template = spec.get("template")
        if template not in TEMPLATES:
            errors.append(
                {
                    "path": "/template",
                    "message": f"must be one of {', '.join(TEMPLATES)}",
                }
            )
        allowed = _CAPTION_KEYS if template == "beat_pulse_captions" else _COMMON_KEYS
        if template in TEMPLATES:
            for key in sorted(set(spec) - allowed):
                errors.append({"path": f"/{key}", "message": "unknown field"})

        audio = spec.get("audio")
        if not isinstance(audio, str) or not audio.strip():
            errors.append({"path": "/audio", "message": "must be a non-empty string path, URL, or asset ref"})

        clips = spec.get("clips")
        if template == "beat_cut":
            if not isinstance(clips, list) or not clips:
                errors.append({"path": "/clips", "message": "must be a non-empty list of clip paths or URLs"})
        if clips is not None:
            if not isinstance(clips, list) or not clips:
                if template != "beat_cut":
                    errors.append({"path": "/clips", "message": "when provided, must be a non-empty list"})
            elif len(clips) > 64:
                errors.append({"path": "/clips", "message": "at most 64 clips are allowed"})
            else:
                for i, clip in enumerate(clips):
                    if not isinstance(clip, str) or not clip.strip():
                        errors.append({"path": f"/clips/{i}", "message": "must be a non-empty string"})

        if template == "beat_pulse_captions":
            captions = spec.get("captions")
            if not isinstance(captions, list) or not captions:
                errors.append({"path": "/captions", "message": "must be a non-empty list of captions"})
            elif len(captions) > 200:
                errors.append({"path": "/captions", "message": "at most 200 captions are allowed"})
            else:
                for i, cap in enumerate(captions):
                    if isinstance(cap, str):
                        if not cap.strip() or len(cap) > 200:
                            errors.append({"path": f"/captions/{i}", "message": "must be 1..200 non-blank characters"})
                    elif isinstance(cap, dict):
                        unknown = set(cap) - {"text", "start_s", "end_s", "beat"}
                        for k in sorted(unknown):
                            errors.append({"path": f"/captions/{i}/{k}", "message": "unknown field"})
                        text = cap.get("text")
                        if not isinstance(text, str) or not text.strip() or len(text) > 200:
                            errors.append({"path": f"/captions/{i}/text", "message": "must be 1..200 characters"})
                        start_s = cap.get("start_s")
                        end_s = cap.get("end_s")
                        beat = cap.get("beat")
                        if start_s is not None and (
                            isinstance(start_s, bool) or not isinstance(start_s, int | float) or start_s < 0
                        ):
                            errors.append({"path": f"/captions/{i}/start_s", "message": "must be a number >= 0"})
                        if end_s is not None and (
                            isinstance(end_s, bool) or not isinstance(end_s, int | float) or end_s <= 0
                        ):
                            errors.append({"path": f"/captions/{i}/end_s", "message": "must be a number > 0"})
                        if (
                            isinstance(start_s, int | float)
                            and not isinstance(start_s, bool)
                            and isinstance(end_s, int | float)
                            and not isinstance(end_s, bool)
                            and end_s <= start_s
                        ):
                            errors.append({"path": f"/captions/{i}/end_s", "message": "must be greater than start_s"})
                        if beat is not None and (isinstance(beat, bool) or not isinstance(beat, int) or beat < 0):
                            errors.append({"path": f"/captions/{i}/beat", "message": "must be an integer >= 0"})
                    else:
                        errors.append({"path": f"/captions/{i}", "message": "must be a string or caption object"})

            for color_key in ("bg_color", "text_color", "accent_color"):
                val = spec.get(color_key)
                if val is not None and (not isinstance(val, str) or not HEX_COLOR_RE.fullmatch(val)):
                    errors.append({"path": f"/{color_key}", "message": "must be a hex color like #0f172a"})

            pulse_scale = spec.get("pulse_scale")
            if pulse_scale is not None and (
                isinstance(pulse_scale, bool)
                or not isinstance(pulse_scale, int | float)
                or not (1.0 <= float(pulse_scale) <= 1.6)
            ):
                errors.append({"path": "/pulse_scale", "message": "must be a number between 1.0 and 1.6"})

            font_size = spec.get("font_size")
            if font_size is not None and (
                isinstance(font_size, bool) or not isinstance(font_size, int) or not (16 <= font_size <= 240)
            ):
                errors.append({"path": "/font_size", "message": "must be an integer between 16 and 240"})

        cut_n = spec.get("cut_every_n_beats")
        if cut_n is not None and (isinstance(cut_n, bool) or not isinstance(cut_n, int) or not (1 <= cut_n <= 64)):
            errors.append({"path": "/cut_every_n_beats", "message": "must be an integer between 1 and 64"})

        start_beat = spec.get("start_beat")
        if start_beat is not None and (
            isinstance(start_beat, bool) or not isinstance(start_beat, int) or not (0 <= start_beat <= 10000)
        ):
            errors.append({"path": "/start_beat", "message": "must be an integer between 0 and 10000"})

        for dim in ("width", "height"):
            val = spec.get(dim)
            if val is not None:
                if isinstance(val, bool) or not isinstance(val, int) or not (160 <= val <= 3840) or val % 2 != 0:
                    errors.append({"path": f"/{dim}", "message": "must be an even integer between 160 and 3840"})

        fps = spec.get("fps")
        if fps is not None and (
            isinstance(fps, bool) or not isinstance(fps, int | float) or not (12 <= float(fps) <= 120)
        ):
            errors.append({"path": "/fps", "message": "must be a number between 12 and 120"})

        duration_s = spec.get("duration_s")
        if duration_s is not None and (
            isinstance(duration_s, bool)
            or not isinstance(duration_s, int | float)
            or not (0.25 <= float(duration_s) <= 600.0)
        ):
            errors.append({"path": "/duration_s", "message": "must be a number between 0.25 and 600"})

        fit = spec.get("fit")
        if fit is not None and fit not in ("cover", "contain"):
            errors.append({"path": "/fit", "message": "must be 'cover' or 'contain'"})

        loop_clips = spec.get("loop_clips")
        if loop_clips is not None and not isinstance(loop_clips, bool):
            errors.append({"path": "/loop_clips", "message": "must be a boolean"})

        if errors:
            raise MotionSpecError(errors)

    def render(self, spec: dict[str, Any], out: Path) -> MotionResult:
        self.validate(spec)
        ok, reason = self.available()
        if not ok:
            raise RuntimeError(reason)

        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)

        template = str(spec["template"])
        width = int(spec.get("width", DEFAULT_WIDTH))
        height = int(spec.get("height", DEFAULT_HEIGHT))
        fps = float(spec.get("fps", DEFAULT_FPS))
        cut_every_n_beats = int(spec.get("cut_every_n_beats", 1))
        start_beat = int(spec.get("start_beat", 0))
        fit = str(spec.get("fit", "cover"))
        loop_clips = bool(spec.get("loop_clips", True))

        with tempfile.TemporaryDirectory(prefix="vs-motion-beats-") as tmp:
            workdir = Path(tmp)
            audio_path = _resolve_asset(str(spec["audio"]), workdir, "audio")
            analysis = analyze_audio(audio_path)
            audio_dur = float(analysis["duration_s"])
            if audio_dur <= 0.0:
                raise RuntimeError("audio file has zero duration")
            target_duration_s = min(audio_dur, float(spec["duration_s"])) if spec.get("duration_s") else audio_dur
            total_frames = max(1, round(target_duration_s * fps))
            exact_duration_s = total_frames / fps

            beat_times = [t for t in analysis["beat_times"] if t < exact_duration_s]
            beat_strengths = analysis["onset_strength"]["per_beat"][: len(beat_times)]
            segments = compute_beat_cuts(
                beat_times,
                exact_duration_s,
                cut_every_n_beats=cut_every_n_beats,
                start_beat=start_beat,
                fps=fps,
            )

            staging_mp4 = workdir / "output.mp4"
            raw_clips = spec.get("clips") or []
            clip_paths = [_resolve_asset(str(c), workdir, f"clip_{i}") for i, c in enumerate(raw_clips)]

            if template == "beat_cut":
                video_only = workdir / "video_only.mp4"
                _render_beat_cut_video(
                    clip_paths=clip_paths,
                    segments=segments,
                    width=width,
                    height=height,
                    fps=fps,
                    fit=fit,
                    loop_clips=loop_clips,
                    out_video=video_only,
                )
                mux_cmd = [
                    _ffmpeg(),
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-protocol_whitelist",
                    "file",
                    "-i",
                    str(video_only),
                    "-i",
                    str(audio_path),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-t",
                    f"{exact_duration_s:.6f}",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-ar",
                    "48000",
                    "-movflags",
                    "+faststart",
                    str(staging_mp4),
                ]
                proc = subprocess.run(mux_cmd, capture_output=True, timeout=DEFAULT_TIMEOUT_S, check=False)
                if proc.returncode != 0:
                    raise RuntimeError(f"ffmpeg audio mux failed: {proc.stderr.decode(errors='replace')[-1000:]}")
            else:
                captions = _normalize_captions(
                    spec["captions"],
                    beat_times,
                    exact_duration_s,
                    cut_every_n_beats,
                    start_beat,
                )
                pulse_scale = float(spec.get("pulse_scale", 1.15))
                font_size = int(spec.get("font_size", 76))
                bg_color = str(spec.get("bg_color", "#0f172a"))
                text_color = str(spec.get("text_color", "#ffffff"))
                accent_color = str(spec.get("accent_color", "#facc15"))

                band_height = min(height, max(240, round(height * 0.30)))
                band_height += band_height % 2
                overlay_mov = workdir / "captions.mov"
                _render_caption_overlay_rgba(
                    width=width,
                    band_height=band_height,
                    fps=fps,
                    total_frames=total_frames,
                    captions=captions,
                    beat_times=beat_times,
                    beat_strengths=beat_strengths,
                    pulse_scale=pulse_scale,
                    font_size=font_size,
                    text_color=text_color,
                    accent_color=accent_color,
                    out_mov=overlay_mov,
                )

                if clip_paths:
                    base_video = workdir / "base.mp4"
                    _render_beat_cut_video(
                        clip_paths=clip_paths,
                        segments=segments,
                        width=width,
                        height=height,
                        fps=fps,
                        fit=fit,
                        loop_clips=loop_clips,
                        out_video=base_video,
                    )
                    compose_cmd = [
                        _ffmpeg(),
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-y",
                        "-protocol_whitelist",
                        "file",
                        "-i",
                        str(base_video),
                        "-i",
                        str(overlay_mov),
                        "-i",
                        str(audio_path),
                        "-filter_complex",
                        "[0:v][1:v]overlay=0:(H-h)/2:shortest=1,format=yuv420p[vout]",
                        "-map",
                        "[vout]",
                        "-map",
                        "2:a:0",
                        "-t",
                        f"{exact_duration_s:.6f}",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-crf",
                        "18",
                        "-pix_fmt",
                        "yuv420p",
                        "-r",
                        f"{fps:g}",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "192k",
                        "-ar",
                        "48000",
                        "-movflags",
                        "+faststart",
                        str(staging_mp4),
                    ]
                else:
                    ff_color = "0x" + bg_color.lstrip("#")
                    compose_cmd = [
                        _ffmpeg(),
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-y",
                        "-f",
                        "lavfi",
                        "-i",
                        f"color=c={ff_color}:s={width}x{height}:r={fps:g}:d={exact_duration_s:.6f}",
                        "-i",
                        str(overlay_mov),
                        "-i",
                        str(audio_path),
                        "-filter_complex",
                        "[0:v][1:v]overlay=0:(H-h)/2:shortest=1,format=yuv420p[vout]",
                        "-map",
                        "[vout]",
                        "-map",
                        "2:a:0",
                        "-t",
                        f"{exact_duration_s:.6f}",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-crf",
                        "18",
                        "-pix_fmt",
                        "yuv420p",
                        "-r",
                        f"{fps:g}",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "192k",
                        "-ar",
                        "48000",
                        "-movflags",
                        "+faststart",
                        str(staging_mp4),
                    ]
                proc = subprocess.run(compose_cmd, capture_output=True, timeout=DEFAULT_TIMEOUT_S, check=False)
                if proc.returncode != 0:
                    raise RuntimeError(
                        f"ffmpeg beat_pulse_captions compose failed: {proc.stderr.decode(errors='replace')[-1000:]}"
                    )

            # Atomically move staged MP4 into place.
            shutil.copyfile(staging_mp4, out.with_suffix(out.suffix + ".tmp"))
            os.replace(out.with_suffix(out.suffix + ".tmp"), out)

        facts = probe_media(out)
        if not facts["has_video"] or not facts["has_audio"]:
            raise RuntimeError("rendered MP4 is missing required video or audio stream")

        cut_times = [round(f_start / fps, 4) for f_start, _ in segments]
        return MotionResult(
            path=out,
            duration_s=facts["duration_s"],
            width=facts["width"],
            height=facts["height"],
            fps=facts["fps"] or fps,
            meta={
                "engine": self.name,
                "template": template,
                "tempo_bpm": analysis["tempo_bpm"],
                "beat_count": len(beat_times),
                "beat_times": beat_times,
                "cut_times": cut_times,
                "segment_count": len(segments),
                "sections": analysis["sections"],
                "video_codec": facts["video_codec"],
                "audio_codec": facts["audio_codec"],
                "size_bytes": facts["size_bytes"],
            },
        )
