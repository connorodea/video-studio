"""CPU ffmpeg media tools (11 tools): trim, merge, speed-ramp, frame-extract, gif-studio,
extract-audio, audio-separate, green-screen, color-correct, video-diff, safe-zone-check.

All tools implement the shared contract in `video_studio.tools.base.Tool`.
"""

from __future__ import annotations

import importlib.util
import json
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from video_studio.effects import filter_path
from video_studio.metadata import SAFE_ZONE as DEFAULT_SAFE_ZONE
from video_studio.render import FONT_PATH, cpu_limits
from video_studio.scenes import SceneError, detect_scenes
from video_studio.tools.base import Tool, ToolInputError, ToolOutput

_FFMPEG_LICENSE = "LGPL-2.1-or-later"
_DEFAULT_TIMEOUT_S = 300
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
_HEX_COLOR_RE = re.compile(r"^(?:#|0x)?([0-9a-fA-F]{6})$")
_NAMED_COLORS: dict[str, str] = {
    "black": "000000",
    "white": "ffffff",
    "red": "ff0000",
    "green": "00ff00",
    "blue": "0000ff",
    "yellow": "ffff00",
    "cyan": "00ffff",
    "magenta": "ff00ff",
    "gray": "808080",
    "grey": "808080",
}
_BITRATE_RE = re.compile(r"^[1-9][0-9]{1,4}[kKmM]$")
_XFADE_TRANSITIONS = frozenset(
    {
        "fade",
        "wipeleft",
        "wiperight",
        "wipeup",
        "wipedown",
        "slideleft",
        "slideright",
        "slideup",
        "slidedown",
        "circlecrop",
        "rectcrop",
        "distance",
        "fadeblack",
        "fadewhite",
        "radial",
        "smoothleft",
        "smoothright",
        "smoothup",
        "smoothdown",
        "circleopen",
        "circleclose",
        "dissolve",
        "pixelize",
    }
)


# ---------- shared helpers ----------


def _ffmpeg_available() -> tuple[bool, str]:
    missing = [bin_name for bin_name in ("ffmpeg", "ffprobe") if shutil.which(bin_name) is None]
    if missing:
        return False, f"missing required binaries on PATH: {', '.join(missing)}"
    return True, ""


def _run_ffmpeg(args: list[str], *, timeout: int = _DEFAULT_TIMEOUT_S) -> subprocess.CompletedProcess[str]:
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", *args]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            preexec_fn=cpu_limits(timeout),
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("ffmpeg is not installed on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"ffmpeg timed out after {timeout}s") from exc
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-2000:]
        raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}): {tail}")
    return proc


def _probe(path: Path, field_path: str = "inputs.video") -> dict[str, Any]:
    if not path.is_file():
        raise ToolInputError([{"path": field_path, "message": f"file does not exist: {path}"}])
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-of", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("ffprobe is not installed on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise ToolInputError([{"path": field_path, "message": "ffprobe timed out reading file"}]) from exc
    if proc.returncode != 0:
        raise ToolInputError([{"path": field_path, "message": "file is not readable by ffprobe"}])
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError as exc:
        raise ToolInputError([{"path": field_path, "message": "ffprobe returned invalid JSON"}]) from exc
    if not isinstance(data, dict):
        raise ToolInputError([{"path": field_path, "message": "unexpected ffprobe response"}])
    return data


def _video_stream(info: dict[str, Any]) -> dict[str, Any] | None:
    for s in info.get("streams") or []:
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic"):
            return s
    return None


def _audio_streams(info: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in (info.get("streams") or []) if s.get("codec_type") == "audio"]


def _duration_s(info: dict[str, Any]) -> float:
    fmt = info.get("format") or {}
    for candidate in (fmt.get("duration"),):
        try:
            val = float(candidate)
            if math.isfinite(val) and val > 0:
                return val
        except (TypeError, ValueError):
            pass
    for s in info.get("streams") or []:
        try:
            val = float(s.get("duration"))
            if math.isfinite(val) and val > 0:
                return val
        except (TypeError, ValueError):
            pass
    return 0.0


def _stream_fps(stream: dict[str, Any], default: float = 30.0) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = str(stream.get(key) or "")
        if "/" in raw:
            num, _, den = raw.partition("/")
            try:
                n, d = float(num), float(den)
                if d > 0 and n > 0:
                    fps = n / d
                    if 1.0 <= fps <= 240.0:
                        return fps
            except ValueError:
                pass
    return default


def _ensure_even(value: int) -> int:
    return max(2, int(value) & ~1)


def _natural_key(name: str) -> tuple[Any, ...]:
    return tuple(int(tok) if tok.isdigit() else tok for tok in re.split(r"([0-9]+)", name))


def _normalize_color_hex(value: str, param_path: str) -> str:
    cleaned = str(value).strip()
    low = cleaned.lower()
    if low in _NAMED_COLORS:
        return _NAMED_COLORS[low]
    m = _HEX_COLOR_RE.fullmatch(cleaned)
    if m:
        return m.group(1).lower()
    raise ToolInputError([{"path": param_path, "message": f"expected hex color (#RRGGBB or 0xRRGGBB), got {value!r}"}])


def _atempo_chain(speed: float) -> str:
    """Build a chain of pitch-preserving ffmpeg `atempo` filters (each stage in [0.5, 2.0])."""
    factors: list[float] = []
    remaining = float(speed)
    while remaining > 2.0:
        factors.append(2.0)
        remaining /= 2.0
    while remaining < 0.5:
        factors.append(0.5)
        remaining /= 0.5
    factors.append(remaining)
    return ",".join(f"atempo={f:.6f}" for f in factors)


def _check_safe_output_name(name: str, param_path: str) -> str:
    if not _SAFE_NAME_RE.fullmatch(name) or name in {".", ".."}:
        raise ToolInputError([{"path": param_path, "message": f"invalid output filename: {name!r}"}])
    return name


def _validate_params(params: dict[str, Any], schema: dict[str, Any]) -> None:
    """Validate `params` against a JSON Schema subset (works with or without jsonschema installed)."""
    errors: list[dict[str, str]] = []
    if not isinstance(params, dict):
        raise ToolInputError([{"path": "params", "message": "params must be a JSON object"}])
    props = schema.get("properties") or {}
    if schema.get("additionalProperties") is False:
        for key in params:
            if key not in props:
                errors.append({"path": f"params.{key}", "message": "unknown parameter"})
    for req in schema.get("required") or []:
        if req not in params or params[req] is None:
            errors.append({"path": f"params.{req}", "message": "required parameter missing"})
    for key, val in params.items():
        if key not in props or val is None:
            continue
        spec = props[key]
        expected = spec.get("type")
        if expected == "boolean" and not isinstance(val, bool):
            errors.append({"path": f"params.{key}", "message": "must be a boolean"})
            continue
        if expected == "integer" and (isinstance(val, bool) or not isinstance(val, int)):
            errors.append({"path": f"params.{key}", "message": "must be an integer"})
            continue
        if expected == "number" and (
            isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val))
        ):
            errors.append({"path": f"params.{key}", "message": "must be a finite number"})
            continue
        if expected == "string" and not isinstance(val, str):
            errors.append({"path": f"params.{key}", "message": "must be a string"})
            continue
        if expected == "array" and not isinstance(val, list):
            errors.append({"path": f"params.{key}", "message": "must be an array"})
            continue
        if "enum" in spec and val not in spec["enum"]:
            errors.append({"path": f"params.{key}", "message": f"must be one of {spec['enum']}"})
            continue
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            if "minimum" in spec and val < spec["minimum"]:
                errors.append({"path": f"params.{key}", "message": f"must be >= {spec['minimum']}"})
            if "exclusiveMinimum" in spec and val <= spec["exclusiveMinimum"]:
                errors.append({"path": f"params.{key}", "message": f"must be > {spec['exclusiveMinimum']}"})
            if "maximum" in spec and val > spec["maximum"]:
                errors.append({"path": f"params.{key}", "message": f"must be <= {spec['maximum']}"})
        if isinstance(val, str):
            if "minLength" in spec and len(val) < spec["minLength"]:
                errors.append({"path": f"params.{key}", "message": f"length must be >= {spec['minLength']}"})
            if "maxLength" in spec and len(val) > spec["maxLength"]:
                errors.append({"path": f"params.{key}", "message": f"length must be <= {spec['maxLength']}"})
        if isinstance(val, list):
            if "minItems" in spec and len(val) < spec["minItems"]:
                errors.append({"path": f"params.{key}", "message": f"must have at least {spec['minItems']} item(s)"})
            if "maxItems" in spec and len(val) > spec["maxItems"]:
                errors.append({"path": f"params.{key}", "message": f"must have at most {spec['maxItems']} item(s)"})
    if errors:
        raise ToolInputError(errors)


def _require_input(inputs: dict[str, Path], key: str, aliases: tuple[str, ...] = ()) -> Path:
    for candidate in (key, *aliases):
        if candidate in inputs and inputs[candidate] is not None:
            p = Path(inputs[candidate])
            if not p.is_file():
                raise ToolInputError([{"path": f"inputs.{candidate}", "message": f"file not found: {p}"}])
            return p
    raise ToolInputError([{"path": f"inputs.{key}", "message": f"missing required input '{key}'"}])


class _FfmpegTool(Tool):
    license: ClassVar[str] = _FFMPEG_LICENSE

    def available(self) -> tuple[bool, str]:
        return _ffmpeg_available()


# ---------- 1. video-trim ----------


class VideoTrimTool(_FfmpegTool):
    name: ClassVar[str] = "video-trim"
    category: ClassVar[str] = "video"
    summary: ClassVar[str] = "Trim a video to a start/end or start/duration window (frame-accurate or stream copy)."
    inputs: ClassVar[dict[str, str]] = {"video": "video/*"}
    params_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "start_s": {"type": "number", "minimum": 0.0, "default": 0.0, "description": "Start time in seconds."},
            "end_s": {"type": "number", "exclusiveMinimum": 0.0, "description": "End time in seconds."},
            "duration_s": {"type": "number", "exclusiveMinimum": 0.0, "description": "Clip duration in seconds."},
            "reencode": {
                "type": "boolean",
                "default": True,
                "description": "Re-encode for frame-accurate cut (false uses fast stream copy).",
            },
            "output_name": {"type": "string", "minLength": 1, "maxLength": 120, "default": "trimmed.mp4"},
        },
    }

    def validate(self, inputs: dict[str, Path], params: dict[str, Any]) -> None:
        _validate_params(params, self.params_schema)
        src = _require_input(inputs, "video", aliases=("media",))
        start_s = float(params.get("start_s", 0.0))
        end_s = params.get("end_s")
        duration_s = params.get("duration_s")
        errors: list[dict[str, str]] = []
        if end_s is not None and duration_s is not None:
            errors.append({"path": "params.duration_s", "message": "specify either end_s or duration_s, not both"})
        if end_s is None and duration_s is None:
            errors.append({"path": "params.end_s", "message": "must specify end_s or duration_s"})
        if end_s is not None and float(end_s) <= start_s:
            errors.append({"path": "params.end_s", "message": "end_s must be greater than start_s"})
        if "output_name" in params and params["output_name"] is not None:
            _check_safe_output_name(str(params["output_name"]), "params.output_name")
        if errors:
            raise ToolInputError(errors)
        info = _probe(src, "inputs.video")
        if _video_stream(info) is None:
            raise ToolInputError([{"path": "inputs.video", "message": "input has no video stream"}])
        src_dur = _duration_s(info)
        if src_dur > 0 and start_s >= src_dur:
            raise ToolInputError(
                [{"path": "params.start_s", "message": f"start_s ({start_s}) exceeds video duration ({src_dur:.2f}s)"}]
            )

    def run(self, inputs: dict[str, Path], params: dict[str, Any], out_dir: Path) -> ToolOutput:
        self.validate(inputs, params)
        src = _require_input(inputs, "video", aliases=("media",))
        out_dir.mkdir(parents=True, exist_ok=True)
        start_s = float(params.get("start_s", 0.0))
        end_s = params.get("end_s")
        duration_s = float(params["duration_s"]) if params.get("duration_s") is not None else float(end_s) - start_s
        reencode = bool(params.get("reencode", True))
        out_name = _check_safe_output_name(str(params.get("output_name", "trimmed.mp4")), "params.output_name")
        if not out_name.lower().endswith(".mp4"):
            out_name += ".mp4"
        out_path = out_dir / out_name

        if reencode:
            cmd = [
                "-ss",
                f"{start_s:.6f}",
                "-i",
                str(src),
                "-t",
                f"{duration_s:.6f}",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "160k",
                "-movflags",
                "+faststart",
                str(out_path),
            ]
        else:
            cmd = [
                "-ss",
                f"{start_s:.6f}",
                "-i",
                str(src),
                "-t",
                f"{duration_s:.6f}",
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(out_path),
            ]
        _run_ffmpeg(cmd)
        out_info = _probe(out_path, "output")
        v = _video_stream(out_info) or {}
        return ToolOutput(
            files=[out_path],
            data={
                "start_s": start_s,
                "requested_duration_s": round(duration_s, 4),
                "output_duration_s": round(_duration_s(out_info), 4),
                "reencoded": reencode,
                "width": int(v.get("width") or 0),
                "height": int(v.get("height") or 0),
                "size_bytes": out_path.stat().st_size,
            },
        )


# ---------- 2. clip-merge ----------


class ClipMergeTool(_FfmpegTool):
    name: ClassVar[str] = "clip-merge"
    category: ClassVar[str] = "video"
    summary: ClassVar[str] = (
        "Normalize fps, resolution and audio across multiple clips and concatenate with optional crossfade."
    )
    inputs: ClassVar[dict[str, str]] = {"clip_1": "video/*", "clip_2": "video/*"}
    params_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "width": {"type": "integer", "minimum": 16, "maximum": 3840},
            "height": {"type": "integer", "minimum": 16, "maximum": 3840},
            "fps": {"type": "number", "minimum": 1.0, "maximum": 120.0, "default": 30.0},
            "sample_rate": {"type": "integer", "minimum": 8000, "maximum": 96000, "default": 48000},
            "crossfade_s": {"type": "number", "minimum": 0.0, "maximum": 10.0, "default": 0.0},
            "transition": {"type": "string", "enum": sorted(_XFADE_TRANSITIONS), "default": "fade"},
            "fit": {"type": "string", "enum": ["contain", "cover"], "default": "contain"},
        },
    }

    @staticmethod
    def _ordered_clips(inputs: dict[str, Path]) -> list[tuple[str, Path]]:
        items = [(k, Path(v)) for k, v in inputs.items() if v is not None]
        items.sort(key=lambda kv: _natural_key(kv[0]))
        return items

    def validate(self, inputs: dict[str, Path], params: dict[str, Any]) -> None:
        _validate_params(params, self.params_schema)
        clips = self._ordered_clips(inputs)
        if len(clips) < 2:
            raise ToolInputError([{"path": "inputs", "message": "clip-merge requires at least 2 video inputs"}])
        crossfade_s = float(params.get("crossfade_s", 0.0))
        min_dur = float("inf")
        for key, path in clips:
            info = _probe(path, f"inputs.{key}")
            if _video_stream(info) is None:
                raise ToolInputError([{"path": f"inputs.{key}", "message": "input has no video stream"}])
            dur = _duration_s(info)
            if dur <= 0:
                raise ToolInputError([{"path": f"inputs.{key}", "message": "input has no readable duration"}])
            min_dur = min(min_dur, dur)
        if crossfade_s > 0 and crossfade_s >= min_dur:
            raise ToolInputError(
                [
                    {
                        "path": "params.crossfade_s",
                        "message": f"crossfade_s ({crossfade_s}) must be less than shortest clip ({min_dur:.2f}s)",
                    }
                ]
            )

    def run(self, inputs: dict[str, Path], params: dict[str, Any], out_dir: Path) -> ToolOutput:
        self.validate(inputs, params)
        out_dir.mkdir(parents=True, exist_ok=True)
        clips = self._ordered_clips(inputs)
        infos = [_probe(path, f"inputs.{key}") for key, path in clips]
        first_v = _video_stream(infos[0]) or {}
        width = _ensure_even(int(params.get("width") or first_v.get("width") or 640))
        height = _ensure_even(int(params.get("height") or first_v.get("height") or 360))
        fps = float(params.get("fps", 30.0))
        fps_int = max(1, round(fps))
        sample_rate = int(params.get("sample_rate", 48000))
        crossfade_s = float(params.get("crossfade_s", 0.0))
        transition = str(params.get("transition", "fade"))
        fit = str(params.get("fit", "contain"))

        scale_chain = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}"
            if fit == "cover"
            else f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black"
        )

        cmd: list[str] = []
        for _, path in clips:
            cmd += ["-i", str(path)]

        filters: list[str] = []
        durations: list[float] = []
        for idx, info in enumerate(infos):
            dur = _duration_s(info)
            durations.append(dur)
            filters.append(
                f"[{idx}:v]{scale_chain},setsar=1,fps=fps={fps_int}:eof_action=pass,"
                f"settb=1/{fps_int},setpts=N,format=yuv420p[v{idx}]"
            )
            if _audio_streams(info):
                filters.append(
                    f"[{idx}:a]aresample={sample_rate},"
                    f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"atrim=duration={dur:.6f},asetpts=PTS-STARTPTS[a{idx}]"
                )
            else:
                filters.append(
                    f"anullsrc=channel_layout=stereo:sample_rate={sample_rate},"
                    f"atrim=duration={dur:.6f},asetpts=PTS-STARTPTS[a{idx}]"
                )

        n = len(clips)
        if crossfade_s <= 0:
            v_in = "".join(f"[v{i}]" for i in range(n))
            a_in = "".join(f"[a{i}]" for i in range(n))
            filters.append(f"{v_in}concat=n={n}:v=1:a=0,fps=fps={fps_int},format=yuv420p[vout]")
            filters.append(f"{a_in}concat=n={n}:v=0:a=1[aout]")
        else:
            cur_v = "v0"
            cur_a = "a0"
            cum_dur = durations[0]
            for i in range(1, n):
                offset = max(0.0, cum_dur - crossfade_s)
                nxt_v = "vout" if i == n - 1 else f"xv{i}"
                nxt_a = "aout" if i == n - 1 else f"xa{i}"
                filters.append(
                    f"[{cur_v}][v{i}]xfade=transition={transition}:duration={crossfade_s:.6f}:offset={offset:.6f},"
                    f"settb=1/{fps_int},setpts=N,fps=fps={fps_int}:eof_action=pass,format=yuv420p[{nxt_v}]"
                )
                filters.append(f"[{cur_a}][a{i}]acrossfade=d={crossfade_s:.6f}:c1=tri:c2=tri[{nxt_a}]")
                cur_v, cur_a = nxt_v, nxt_a
                cum_dur = offset + durations[i]

        out_path = out_dir / "merged.mp4"
        cmd += [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            str(out_path),
        ]
        _run_ffmpeg(cmd)
        out_info = _probe(out_path, "output")
        return ToolOutput(
            files=[out_path],
            data={
                "clip_count": n,
                "width": width,
                "height": height,
                "fps": fps_int,
                "crossfade_s": crossfade_s,
                "transition": transition if crossfade_s > 0 else "none",
                "output_duration_s": round(_duration_s(out_info), 4),
                "size_bytes": out_path.stat().st_size,
            },
        )


# ---------- 3. speed-ramp ----------


class SpeedRampTool(_FfmpegTool):
    name: ClassVar[str] = "speed-ramp"
    category: ClassVar[str] = "video"
    summary: ClassVar[str] = "Apply a constant or keyframed speed curve with pitch-corrected audio atempo."
    inputs: ClassVar[dict[str, str]] = {"video": "video/*"}
    params_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "speed": {
                "type": "number",
                "minimum": 0.25,
                "maximum": 4.0,
                "description": "Constant speed factor (shorthand when keyframes are omitted).",
            },
            "keyframes": {
                "type": "array",
                "minItems": 1,
                "maxItems": 32,
                "description": "List of {t: seconds, speed: factor (0.25..4.0)} curve points.",
                "items": {
                    "type": "object",
                    "required": ["t", "speed"],
                    "properties": {
                        "t": {"type": "number", "minimum": 0.0},
                        "speed": {"type": "number", "minimum": 0.25, "maximum": 4.0},
                    },
                },
            },
            "preserve_pitch": {
                "type": "boolean",
                "default": True,
                "description": "Keep audio pitch via chained atempo filters (false shifts pitch).",
            },
            "segments": {
                "type": "integer",
                "minimum": 1,
                "maximum": 16,
                "default": 4,
                "description": "Sub-segments per ramp interval when speed changes between keyframes.",
            },
        },
    }

    @staticmethod
    def _parse_keyframes(params: dict[str, Any]) -> list[tuple[float, float]]:
        raw_kf = params.get("keyframes")
        if raw_kf is not None:
            pts: list[tuple[float, float]] = []
            for idx, item in enumerate(raw_kf):
                if not isinstance(item, dict) or "t" not in item or "speed" not in item:
                    raise ToolInputError(
                        [{"path": f"params.keyframes[{idx}]", "message": "each keyframe requires numeric t and speed"}]
                    )
                t_val, s_val = item["t"], item["speed"]
                if isinstance(t_val, bool) or not isinstance(t_val, (int, float)) or t_val < 0:
                    raise ToolInputError([{"path": f"params.keyframes[{idx}].t", "message": "t must be >= 0"}])
                if isinstance(s_val, bool) or not isinstance(s_val, (int, float)) or not (0.25 <= float(s_val) <= 4.0):
                    raise ToolInputError(
                        [{"path": f"params.keyframes[{idx}].speed", "message": "speed must be between 0.25 and 4.0"}]
                    )
                pts.append((float(t_val), float(s_val)))
            pts.sort(key=lambda pair: pair[0])
            return pts
        if params.get("speed") is not None:
            return [(0.0, float(params["speed"]))]
        raise ToolInputError([{"path": "params.keyframes", "message": "provide either keyframes or speed"}])

    def validate(self, inputs: dict[str, Path], params: dict[str, Any]) -> None:
        _validate_params(params, self.params_schema)
        src = _require_input(inputs, "video", aliases=("media",))
        self._parse_keyframes(params)
        info = _probe(src, "inputs.video")
        if _video_stream(info) is None:
            raise ToolInputError([{"path": "inputs.video", "message": "input has no video stream"}])
        if _duration_s(info) <= 0:
            raise ToolInputError([{"path": "inputs.video", "message": "input has no readable duration"}])

    @staticmethod
    def _build_segments(
        keyframes: list[tuple[float, float]], duration: float, sub_segments: int
    ) -> list[tuple[float, float, float]]:
        """Build contiguous (start_s, end_s, speed) segments covering [0, duration]."""
        pts = [(t, s) for t, s in keyframes if t <= duration]
        if not pts:
            pts = [(0.0, keyframes[0][1])]
        if pts[0][0] > 0.0:
            pts.insert(0, (0.0, pts[0][1]))
        if pts[-1][0] < duration:
            pts.append((duration, pts[-1][1]))

        # Deduplicate identical timestamps (keep last speed for a given t).
        dedup: list[tuple[float, float]] = []
        for t, s in pts:
            if dedup and abs(dedup[-1][0] - t) < 1e-4:
                dedup[-1] = (t, s)
            else:
                dedup.append((t, s))

        segs: list[tuple[float, float, float]] = []
        for (t0, s0), (t1, s1) in zip(dedup, dedup[1:], strict=False):
            span = t1 - t0
            if span < 0.02:
                continue
            if abs(s1 - s0) < 1e-3 or sub_segments <= 1:
                segs.append((t0, t1, s0))
            else:
                steps = min(sub_segments, max(1, int(span / 0.05)))
                for k in range(steps):
                    a = t0 + span * k / steps
                    b = t0 + span * (k + 1) / steps
                    frac = (k + 0.5) / steps
                    spd = s0 + (s1 - s0) * frac
                    segs.append((a, b, spd))
        return segs or [(0.0, duration, keyframes[0][1])]

    def run(self, inputs: dict[str, Path], params: dict[str, Any], out_dir: Path) -> ToolOutput:
        self.validate(inputs, params)
        src = _require_input(inputs, "video", aliases=("media",))
        out_dir.mkdir(parents=True, exist_ok=True)
        info = _probe(src, "inputs.video")
        v_stream = _video_stream(info) or {}
        a_streams = _audio_streams(info)
        has_audio = bool(a_streams)
        sample_rate = int(a_streams[0].get("sample_rate") or 48000) if has_audio else 48000
        fps = max(1, round(_stream_fps(v_stream, 30.0)))
        duration = _duration_s(info)
        keyframes = self._parse_keyframes(params)
        preserve_pitch = bool(params.get("preserve_pitch", True))
        sub_segments = int(params.get("segments", 4))
        segs = self._build_segments(keyframes, duration, sub_segments)

        filters: list[str] = []
        for i, (a, b, spd) in enumerate(segs):
            filters.append(f"[0:v]trim=start={a:.6f}:end={b:.6f},setpts=(PTS-STARTPTS)/{spd:.6f}[v{i}]")
            if has_audio:
                if preserve_pitch:
                    audio_fx = _atempo_chain(spd)
                else:
                    audio_fx = f"asetrate={int(round(sample_rate * spd))},aresample={sample_rate}"
                filters.append(f"[0:a]atrim=start={a:.6f}:end={b:.6f},asetpts=PTS-STARTPTS,{audio_fx}[a{i}]")

        n = len(segs)
        v_in = "".join(f"[v{i}]" for i in range(n))
        filters.append(f"{v_in}concat=n={n}:v=1:a=0,fps=fps={fps},format=yuv420p[vout]")
        if has_audio:
            a_in = "".join(f"[a{i}]" for i in range(n))
            filters.append(f"{a_in}concat=n={n}:v=0:a=1[aout]")

        out_path = out_dir / "speed_ramped.mp4"
        cmd = [
            "-i",
            str(src),
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[vout]",
        ]
        if has_audio:
            cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "160k"]
        cmd += [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_path),
        ]
        _run_ffmpeg(cmd)
        out_info = _probe(out_path, "output")
        return ToolOutput(
            files=[out_path],
            data={
                "input_duration_s": round(duration, 4),
                "output_duration_s": round(_duration_s(out_info), 4),
                "preserve_pitch": preserve_pitch,
                "keyframes": [{"t": t, "speed": s} for t, s in keyframes],
                "segment_count": n,
                "has_audio": has_audio,
                "size_bytes": out_path.stat().st_size,
            },
        )


# ---------- 4. frame-extract ----------


class FrameExtractTool(_FfmpegTool):
    name: ClassVar[str] = "frame-extract"
    category: ClassVar[str] = "video"
    summary: ClassVar[str] = "Extract PNG frames every N seconds, at explicit timestamps, or at detected scene changes."
    inputs: ClassVar[dict[str, str]] = {"video": "video/*"}
    params_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "mode": {"type": "string", "enum": ["interval", "timestamps", "scene_changes"], "default": "interval"},
            "interval_s": {"type": "number", "exclusiveMinimum": 0.0, "default": 1.0},
            "timestamps": {
                "type": "array",
                "minItems": 1,
                "maxItems": 200,
                "items": {"type": "number", "minimum": 0.0},
            },
            "scene_threshold": {"type": "number", "minimum": 0.01, "maximum": 1.0, "default": 0.3},
            "max_frames": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            "width": {"type": "integer", "minimum": 16, "maximum": 3840},
        },
    }

    def validate(self, inputs: dict[str, Path], params: dict[str, Any]) -> None:
        _validate_params(params, self.params_schema)
        src = _require_input(inputs, "video", aliases=("media",))
        mode = str(params.get("mode", "interval"))
        if mode == "timestamps":
            ts = params.get("timestamps")
            if not ts:
                raise ToolInputError(
                    [{"path": "params.timestamps", "message": "timestamps array is required in timestamps mode"}]
                )
            for idx, val in enumerate(ts):
                if isinstance(val, bool) or not isinstance(val, (int, float)) or float(val) < 0:
                    raise ToolInputError([{"path": f"params.timestamps[{idx}]", "message": "timestamp must be >= 0"}])
        info = _probe(src, "inputs.video")
        if _video_stream(info) is None:
            raise ToolInputError([{"path": "inputs.video", "message": "input has no video stream"}])

    def run(self, inputs: dict[str, Path], params: dict[str, Any], out_dir: Path) -> ToolOutput:
        self.validate(inputs, params)
        src = _require_input(inputs, "video", aliases=("media",))
        out_dir.mkdir(parents=True, exist_ok=True)
        info = _probe(src, "inputs.video")
        duration = _duration_s(info)
        mode = str(params.get("mode", "interval"))
        max_frames = int(params.get("max_frames", 50))
        width = params.get("width")
        scale_vf = f"scale={int(width)}:-2" if width else None

        files: list[Path] = []
        records: list[dict[str, Any]] = []

        if mode == "interval":
            interval_s = float(params.get("interval_s", 1.0))
            vf_parts = [f"fps=1/{interval_s:.6f}"]
            if scale_vf:
                vf_parts.append(scale_vf)
            pattern = out_dir / "frame_%04d.png"
            _run_ffmpeg(["-i", str(src), "-vf", ",".join(vf_parts), "-frames:v", str(max_frames), str(pattern)])
            files = sorted(out_dir.glob("frame_*.png"))
            for idx, f in enumerate(files):
                records.append({"file": f.name, "timestamp_s": round(idx * interval_s, 4)})
        else:
            if mode == "timestamps":
                times = [float(t) for t in params["timestamps"]][:max_frames]
            else:
                threshold = float(params.get("scene_threshold", 0.3))
                try:
                    scenes = detect_scenes(src, threshold=threshold)
                except SceneError as exc:
                    raise ToolInputError([{"path": "inputs.video", "message": str(exc)}]) from exc
                times = [start for start, _ in scenes][:max_frames]
            for idx, t in enumerate(times, 1):
                clamped = min(max(0.0, t), max(0.0, duration - 0.02)) if duration > 0 else max(0.0, t)
                target = out_dir / f"frame_{idx:04d}.png"
                cmd = ["-ss", f"{clamped:.6f}", "-i", str(src)]
                if scale_vf:
                    cmd += ["-vf", scale_vf]
                cmd += ["-frames:v", "1", str(target)]
                _run_ffmpeg(cmd)
                if target.is_file():
                    files.append(target)
                    records.append({"file": target.name, "timestamp_s": round(clamped, 4)})

        return ToolOutput(
            files=files,
            data={"mode": mode, "count": len(files), "frames": records},
        )


# ---------- 5. gif-studio ----------


class GifStudioTool(_FfmpegTool):
    name: ClassVar[str] = "gif-studio"
    category: ClassVar[str] = "video"
    summary: ClassVar[str] = "Convert video to an optimized palette GIF with custom fps, width, loop, and text overlay."
    inputs: ClassVar[dict[str, str]] = {"video": "video/*"}
    params_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "fps": {"type": "number", "minimum": 1.0, "maximum": 30.0, "default": 12.0},
            "width": {"type": "integer", "minimum": 32, "maximum": 1920, "default": 480},
            "loop": {
                "type": "integer",
                "minimum": -1,
                "maximum": 65535,
                "default": 0,
                "description": "0 = loop forever, -1 = no loop, N = repeat N times.",
            },
            "start_s": {"type": "number", "minimum": 0.0},
            "duration_s": {"type": "number", "exclusiveMinimum": 0.0},
            "text": {"type": "string", "maxLength": 200},
            "text_position": {"type": "string", "enum": ["top", "center", "bottom"], "default": "bottom"},
            "font_size": {"type": "integer", "minimum": 10, "maximum": 120, "default": 28},
            "text_color": {"type": "string", "default": "#ffffff"},
            "dither": {
                "type": "string",
                "enum": ["sierra2_4a", "bayer", "floyd_steinberg", "none"],
                "default": "sierra2_4a",
            },
        },
    }

    def validate(self, inputs: dict[str, Path], params: dict[str, Any]) -> None:
        _validate_params(params, self.params_schema)
        src = _require_input(inputs, "video", aliases=("media",))
        if "text_color" in params and params["text_color"] is not None:
            _normalize_color_hex(str(params["text_color"]), "params.text_color")
        info = _probe(src, "inputs.video")
        if _video_stream(info) is None:
            raise ToolInputError([{"path": "inputs.video", "message": "input has no video stream"}])

    @staticmethod
    def _render_text_overlay(
        width: int, height: int, text: str, position: str, font_size: int, color_hex: str, dest: Path
    ) -> None:
        img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        if FONT_PATH.is_file():
            font: Any = ImageFont.truetype(str(FONT_PATH), font_size)
        else:
            font = ImageFont.load_default()
        bbox = draw.textbbox((0, 0), text, font=font, stroke_width=2)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        x = max(4, (width - tw) // 2)
        pad = max(8, height // 20)
        if position == "top":
            y = pad
        elif position == "center":
            y = max(4, (height - th) // 2)
        else:
            y = max(4, height - th - pad)
        r, g, b = int(color_hex[0:2], 16), int(color_hex[2:4], 16), int(color_hex[4:6], 16)
        draw.rounded_rectangle(
            [max(0, x - 8), max(0, y - 4), min(width, x + tw + 8), min(height, y + th + 6)],
            radius=6,
            fill=(0, 0, 0, 150),
        )
        draw.text((x, y), text, font=font, fill=(r, g, b, 255), stroke_width=2, stroke_fill=(0, 0, 0, 255))
        img.save(dest, format="PNG")

    def run(self, inputs: dict[str, Path], params: dict[str, Any], out_dir: Path) -> ToolOutput:
        self.validate(inputs, params)
        src = _require_input(inputs, "video", aliases=("media",))
        out_dir.mkdir(parents=True, exist_ok=True)
        info = _probe(src, "inputs.video")
        v = _video_stream(info) or {}
        src_w, src_h = int(v.get("width") or 320), int(v.get("height") or 240)

        fps = float(params.get("fps", 12.0))
        width = int(params.get("width", 480))
        height = max(2, round(src_h * width / max(1, src_w)))
        loop = int(params.get("loop", 0))
        dither = str(params.get("dither", "sierra2_4a"))
        text = str(params.get("text") or "").strip()
        text_pos = str(params.get("text_position", "bottom"))
        font_size = int(params.get("font_size", 28))
        color_hex = _normalize_color_hex(str(params.get("text_color", "#ffffff")), "params.text_color")

        out_path = out_dir / "output.gif"
        base_in: list[str] = []
        if params.get("start_s") is not None:
            base_in += ["-ss", f"{float(params['start_s']):.6f}"]
        base_in += ["-i", str(src)]
        if params.get("duration_s") is not None:
            base_in += ["-t", f"{float(params['duration_s']):.6f}"]

        with tempfile.TemporaryDirectory(prefix="gif-studio-") as tmp:
            if text:
                overlay_png = Path(tmp) / "overlay.png"
                self._render_text_overlay(width, height, text, text_pos, font_size, color_hex, overlay_png)
                fc = (
                    f"[0:v]fps={fps:.4f},scale={width}:{height}:flags=lanczos[base];"
                    f"[base][1:v]overlay=0:0:format=auto,split[s0][s1];"
                    f"[s0]palettegen=stats_mode=diff[p];"
                    f"[s1][p]paletteuse=dither={dither}"
                )
                cmd = [*base_in, "-i", str(overlay_png), "-filter_complex", fc, "-loop", str(loop), str(out_path)]
            else:
                fc = (
                    f"[0:v]fps={fps:.4f},scale={width}:{height}:flags=lanczos,split[s0][s1];"
                    f"[s0]palettegen=stats_mode=diff[p];"
                    f"[s1][p]paletteuse=dither={dither}"
                )
                cmd = [*base_in, "-filter_complex", fc, "-loop", str(loop), str(out_path)]
            _run_ffmpeg(cmd)

        with Image.open(out_path) as gif_img:
            n_frames = getattr(gif_img, "n_frames", 1)
            gw, gh = gif_img.size
        return ToolOutput(
            files=[out_path],
            data={
                "width": gw,
                "height": gh,
                "fps": fps,
                "loop": loop,
                "dither": dither,
                "text": text or None,
                "frames": n_frames,
                "size_bytes": out_path.stat().st_size,
            },
        )


# ---------- 6. extract-audio ----------


class ExtractAudioTool(_FfmpegTool):
    name: ClassVar[str] = "extract-audio"
    category: ClassVar[str] = "audio"
    summary: ClassVar[str] = "Extract the audio track from video or audio media as MP3, WAV, or AAC."
    inputs: ClassVar[dict[str, str]] = {"video": "video/*,audio/*"}
    params_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "format": {"type": "string", "enum": ["mp3", "wav", "aac"], "default": "mp3"},
            "bitrate": {"type": "string", "default": "192k"},
            "sample_rate": {"type": "integer", "minimum": 8000, "maximum": 96000},
            "channels": {"type": "integer", "minimum": 1, "maximum": 2},
            "start_s": {"type": "number", "minimum": 0.0},
            "duration_s": {"type": "number", "exclusiveMinimum": 0.0},
        },
    }

    def validate(self, inputs: dict[str, Path], params: dict[str, Any]) -> None:
        _validate_params(params, self.params_schema)
        src = _require_input(inputs, "video", aliases=("media", "audio"))
        bitrate = str(params.get("bitrate", "192k"))
        if not _BITRATE_RE.fullmatch(bitrate):
            raise ToolInputError([{"path": "params.bitrate", "message": "bitrate must look like 128k, 192k, or 320k"}])
        info = _probe(src, "inputs.video")
        if not _audio_streams(info):
            raise ToolInputError([{"path": "inputs.video", "message": "input has no audio stream"}])

    def run(self, inputs: dict[str, Path], params: dict[str, Any], out_dir: Path) -> ToolOutput:
        self.validate(inputs, params)
        src = _require_input(inputs, "video", aliases=("media", "audio"))
        out_dir.mkdir(parents=True, exist_ok=True)
        fmt = str(params.get("format", "mp3"))
        bitrate = str(params.get("bitrate", "192k"))
        out_path = out_dir / f"audio.{fmt}"

        cmd: list[str] = []
        if params.get("start_s") is not None:
            cmd += ["-ss", f"{float(params['start_s']):.6f}"]
        cmd += ["-i", str(src)]
        if params.get("duration_s") is not None:
            cmd += ["-t", f"{float(params['duration_s']):.6f}"]
        cmd += ["-vn", "-map", "0:a:0"]
        if params.get("sample_rate") is not None:
            cmd += ["-ar", str(int(params["sample_rate"]))]
        if params.get("channels") is not None:
            cmd += ["-ac", str(int(params["channels"]))]
        if fmt == "mp3":
            cmd += ["-c:a", "libmp3lame", "-b:a", bitrate]
        elif fmt == "wav":
            cmd += ["-c:a", "pcm_s16le"]
        else:
            cmd += ["-c:a", "aac", "-b:a", bitrate, "-f", "adts"]
        cmd.append(str(out_path))
        _run_ffmpeg(cmd)

        out_info = _probe(out_path, "output")
        a_out = (_audio_streams(out_info) or [{}])[0]
        return ToolOutput(
            files=[out_path],
            data={
                "format": fmt,
                "duration_s": round(_duration_s(out_info), 4),
                "sample_rate": int(a_out.get("sample_rate") or 0),
                "channels": int(a_out.get("channels") or 0),
                "size_bytes": out_path.stat().st_size,
            },
        )


# ---------- 7. audio-separate ----------


class AudioSeparateTool(_FfmpegTool):
    name: ClassVar[str] = "audio-separate"
    category: ClassVar[str] = "audio"
    summary: ClassVar[str] = "Split audio tracks and/or individual channels into separate output files."
    inputs: ClassVar[dict[str, str]] = {"media": "video/*,audio/*"}
    params_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "mode": {"type": "string", "enum": ["channels", "tracks", "both"], "default": "channels"},
            "format": {"type": "string", "enum": ["wav", "mp3", "aac"], "default": "wav"},
        },
    }

    def validate(self, inputs: dict[str, Path], params: dict[str, Any]) -> None:
        _validate_params(params, self.params_schema)
        src = _require_input(inputs, "media", aliases=("audio", "video"))
        info = _probe(src, "inputs.media")
        if not _audio_streams(info):
            raise ToolInputError([{"path": "inputs.media", "message": "input has no audio stream"}])

    @staticmethod
    def _codec_args(fmt: str) -> list[str]:
        if fmt == "mp3":
            return ["-c:a", "libmp3lame", "-b:a", "192k"]
        if fmt == "aac":
            return ["-c:a", "aac", "-b:a", "192k", "-f", "adts"]
        return ["-c:a", "pcm_s16le"]

    def run(self, inputs: dict[str, Path], params: dict[str, Any], out_dir: Path) -> ToolOutput:
        self.validate(inputs, params)
        src = _require_input(inputs, "media", aliases=("audio", "video"))
        out_dir.mkdir(parents=True, exist_ok=True)
        mode = str(params.get("mode", "channels"))
        fmt = str(params.get("format", "wav"))
        codec = self._codec_args(fmt)

        info = _probe(src, "inputs.media")
        tracks = _audio_streams(info)
        files: list[Path] = []
        outputs: list[dict[str, Any]] = []

        if mode in ("tracks", "both"):
            for t_idx, stream in enumerate(tracks):
                out_path = out_dir / f"track_{t_idx}.{fmt}"
                _run_ffmpeg(["-i", str(src), "-vn", "-map", f"0:a:{t_idx}", *codec, str(out_path)])
                files.append(out_path)
                outputs.append(
                    {
                        "file": out_path.name,
                        "kind": "track",
                        "track": t_idx,
                        "channels": int(stream.get("channels") or 1),
                    }
                )

        if mode in ("channels", "both"):
            channel_names = {0: "left", 1: "right"}
            target_tracks = list(enumerate(tracks)) if mode == "both" else [(0, tracks[0])]
            for t_idx, stream in target_tracks:
                ch_count = max(1, int(stream.get("channels") or 1))
                for ch in range(ch_count):
                    if ch_count == 1:
                        label = "mono"
                    elif ch_count == 2:
                        label = channel_names[ch]
                    else:
                        label = f"ch{ch}"
                    prefix = f"track_{t_idx}_" if mode == "both" else ""
                    out_path = out_dir / f"{prefix}channel_{ch}_{label}.{fmt}"
                    _run_ffmpeg(
                        [
                            "-i",
                            str(src),
                            "-vn",
                            "-map",
                            f"0:a:{t_idx}",
                            "-af",
                            f"pan=mono|c0=c{ch}",
                            *codec,
                            str(out_path),
                        ]
                    )
                    files.append(out_path)
                    outputs.append(
                        {
                            "file": out_path.name,
                            "kind": "channel",
                            "track": t_idx,
                            "channel": ch,
                            "label": label,
                        }
                    )

        return ToolOutput(
            files=files,
            data={"mode": mode, "format": fmt, "track_count": len(tracks), "outputs": outputs},
        )


# ---------- 8. green-screen ----------


class GreenScreenTool(_FfmpegTool):
    name: ClassVar[str] = "green-screen"
    category: ClassVar[str] = "video"
    summary: ClassVar[str] = (
        "Key out a green/blue screen with chromakey/colorkey + spill suppression and replace the background."
    )
    inputs: ClassVar[dict[str, str]] = {"video": "video/*", "background": "image/*,video/* (optional)"}
    params_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "key_mode": {"type": "string", "enum": ["chromakey", "colorkey"], "default": "chromakey"},
            "color": {"type": "string", "default": "#00ff00", "description": "Key color hex (#00ff00, #0000ff, etc.)."},
            "similarity": {"type": "number", "minimum": 0.01, "maximum": 1.0, "default": 0.25},
            "blend": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.08},
            "despill": {"type": "boolean", "default": True},
            "despill_mix": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.5},
            "bg_color": {
                "type": "string",
                "default": "#000000",
                "description": "Solid replacement color when no background input is supplied.",
            },
        },
    }

    def validate(self, inputs: dict[str, Path], params: dict[str, Any]) -> None:
        _validate_params(params, self.params_schema)
        src = _require_input(inputs, "video", aliases=("media",))
        _normalize_color_hex(str(params.get("color", "#00ff00")), "params.color")
        _normalize_color_hex(str(params.get("bg_color", "#000000")), "params.bg_color")
        info = _probe(src, "inputs.video")
        if _video_stream(info) is None:
            raise ToolInputError([{"path": "inputs.video", "message": "input has no video stream"}])
        bg = inputs.get("background")
        if bg is not None:
            bg_path = Path(bg)
            if not bg_path.is_file():
                raise ToolInputError([{"path": "inputs.background", "message": f"background not found: {bg_path}"}])

    @staticmethod
    def _is_image_file(path: Path) -> bool:
        try:
            with Image.open(path) as img:
                img.verify()
            return True
        except Exception:  # noqa: BLE001
            return False

    def run(self, inputs: dict[str, Path], params: dict[str, Any], out_dir: Path) -> ToolOutput:
        self.validate(inputs, params)
        src = _require_input(inputs, "video", aliases=("media",))
        out_dir.mkdir(parents=True, exist_ok=True)
        info = _probe(src, "inputs.video")
        v = _video_stream(info) or {}
        width = _ensure_even(int(v.get("width") or 640))
        height = _ensure_even(int(v.get("height") or 360))
        fps = max(1, round(_stream_fps(v, 30.0)))
        dur = max(0.1, _duration_s(info))
        has_audio = bool(_audio_streams(info))

        key_mode = str(params.get("key_mode", "chromakey"))
        key_hex = _normalize_color_hex(str(params.get("color", "#00ff00")), "params.color")
        bg_hex = _normalize_color_hex(str(params.get("bg_color", "#000000")), "params.bg_color")
        similarity = float(params.get("similarity", 0.25))
        blend = float(params.get("blend", 0.08))
        despill = bool(params.get("despill", True))
        despill_mix = float(params.get("despill_mix", 0.5))

        g_val = int(key_hex[2:4], 16)
        b_val = int(key_hex[4:6], 16)
        despill_type = "blue" if b_val > g_val else "green"

        fg_chain = f"[0:v]format=rgba,{key_mode}=0x{key_hex}:{similarity:.4f}:{blend:.4f}"
        if despill:
            fg_chain += f",despill=type={despill_type}:mix={despill_mix:.4f}"
        fg_chain += "[fg]"

        bg_input = inputs.get("background")
        cmd: list[str] = ["-i", str(src)]
        if bg_input is not None:
            bg_path = Path(bg_input)
            if self._is_image_file(bg_path):
                bg_type = "image"
                cmd += ["-loop", "1", "-i", str(bg_path)]
            else:
                bg_type = "video"
                cmd += ["-stream_loop", "-1", "-i", str(bg_path)]
            bg_chain = (
                f"[1:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},setsar=1,fps=fps={fps},format=rgba[bg]"
            )
            fc = f"{bg_chain};{fg_chain};[bg][fg]overlay=0:0:shortest=1:format=auto,format=yuv420p[vout]"
        else:
            bg_type = "color"
            bg_chain = f"color=c=0x{bg_hex}:s={width}x{height}:r={fps}:d={dur + 1.0:.4f},format=rgba[bg]"
            fc = f"{bg_chain};{fg_chain};[bg][fg]overlay=0:0:shortest=1:format=auto,format=yuv420p[vout]"

        out_path = out_dir / "keyed.mp4"
        cmd += ["-filter_complex", fc, "-map", "[vout]"]
        if has_audio:
            cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "160k"]
        cmd += [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_path),
        ]
        _run_ffmpeg(cmd)
        out_info = _probe(out_path, "output")
        return ToolOutput(
            files=[out_path],
            data={
                "key_mode": key_mode,
                "color": f"#{key_hex}",
                "despill": despill,
                "despill_type": despill_type if despill else None,
                "background_type": bg_type,
                "width": width,
                "height": height,
                "output_duration_s": round(_duration_s(out_info), 4),
                "size_bytes": out_path.stat().st_size,
            },
        )


# ---------- 9. color-correct ----------


class ColorCorrectTool(_FfmpegTool):
    name: ClassVar[str] = "color-correct"
    category: ClassVar[str] = "video"
    summary: ClassVar[str] = (
        "Auto-level, auto white-balance, adjust brightness/contrast/saturation/gamma, and apply a .cube 3D LUT."
    )
    inputs: ClassVar[dict[str, str]] = {"video": "video/*", "lut": "application/octet-stream (optional .cube)"}
    params_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "auto_levels": {"type": "boolean", "default": True},
            "auto_white_balance": {"type": "boolean", "default": False},
            "brightness": {"type": "number", "minimum": -1.0, "maximum": 1.0, "default": 0.0},
            "contrast": {"type": "number", "minimum": 0.0, "maximum": 3.0, "default": 1.0},
            "saturation": {"type": "number", "minimum": 0.0, "maximum": 3.0, "default": 1.0},
            "gamma": {"type": "number", "minimum": 0.1, "maximum": 10.0, "default": 1.0},
            "lut_strength": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 1.0},
        },
    }

    def validate(self, inputs: dict[str, Path], params: dict[str, Any]) -> None:
        _validate_params(params, self.params_schema)
        src = _require_input(inputs, "video", aliases=("media",))
        info = _probe(src, "inputs.video")
        if _video_stream(info) is None:
            raise ToolInputError([{"path": "inputs.video", "message": "input has no video stream"}])
        lut = inputs.get("lut")
        if lut is not None:
            lut_path = Path(lut)
            if not lut_path.is_file():
                raise ToolInputError([{"path": "inputs.lut", "message": f"LUT file not found: {lut_path}"}])
            if lut_path.suffix.lower() != ".cube":
                raise ToolInputError([{"path": "inputs.lut", "message": "LUT input must be a .cube file"}])
            if lut_path.stat().st_size == 0:
                raise ToolInputError([{"path": "inputs.lut", "message": "LUT file is empty"}])

    @staticmethod
    def _estimate_wb_shifts(src: Path, sample_t: float) -> tuple[float, float, float]:
        """Gray-world white-balance estimation from a sampled frame -> colorbalance midtone shifts."""
        with tempfile.TemporaryDirectory(prefix="wb-sample-") as tmp:
            frame_png = Path(tmp) / "sample.png"
            _run_ffmpeg(["-ss", f"{sample_t:.4f}", "-i", str(src), "-frames:v", "1", str(frame_png)])
            if not frame_png.is_file():
                return 0.0, 0.0, 0.0
            with Image.open(frame_png) as img:
                arr = np.asarray(img.convert("RGB"), dtype=np.float32)
        means = arr.mean(axis=(0, 1))
        avg = float(means.mean())
        if avg < 1.0:
            return 0.0, 0.0, 0.0
        shifts = []
        for ch_mean in means:
            delta = (avg - float(ch_mean)) / 255.0
            shifts.append(round(max(-0.35, min(0.35, delta)), 4))
        return shifts[0], shifts[1], shifts[2]

    def run(self, inputs: dict[str, Path], params: dict[str, Any], out_dir: Path) -> ToolOutput:
        self.validate(inputs, params)
        src = _require_input(inputs, "video", aliases=("media",))
        out_dir.mkdir(parents=True, exist_ok=True)
        info = _probe(src, "inputs.video")
        has_audio = bool(_audio_streams(info))
        dur = _duration_s(info)

        auto_levels = bool(params.get("auto_levels", True))
        auto_wb = bool(params.get("auto_white_balance", False))
        brightness = float(params.get("brightness", 0.0))
        contrast = float(params.get("contrast", 1.0))
        saturation = float(params.get("saturation", 1.0))
        gamma = float(params.get("gamma", 1.0))
        lut_strength = float(params.get("lut_strength", 1.0))
        lut_input = inputs.get("lut")

        chain: list[str] = []
        applied: list[str] = []
        wb_shifts: list[float] | None = None

        if auto_levels:
            chain.append("normalize=blackpt=black:whitept=white:smoothing=10:independence=0.2")
            applied.append("auto_levels")

        if auto_wb:
            rm, gm, bm = self._estimate_wb_shifts(src, dur / 2.0 if dur > 0 else 0.0)
            wb_shifts = [rm, gm, bm]
            if any(abs(x) >= 0.005 for x in wb_shifts):
                chain.append(f"colorbalance=rm={rm:.4f}:gm={gm:.4f}:bm={bm:.4f}")
                applied.append("auto_white_balance")

        if (
            abs(brightness) > 1e-4
            or abs(contrast - 1.0) > 1e-4
            or abs(saturation - 1.0) > 1e-4
            or abs(gamma - 1.0) > 1e-4
        ):
            chain.append(
                f"eq=brightness={brightness:.4f}:contrast={contrast:.4f}:saturation={saturation:.4f}:gamma={gamma:.4f}"
            )
            applied.append("eq")

        fc_parts: list[str] = []
        cur = "0:v"
        if chain:
            fc_parts.append(f"[{cur}]{','.join(chain)}[c0]")
            cur = "c0"

        lut_applied = False
        if lut_input is not None and lut_strength > 0.0:
            lut_path = Path(lut_input).resolve()
            lut_filter = f"lut3d=file={filter_path(lut_path)}:interp=tetrahedral"
            if lut_strength >= 0.999:
                fc_parts.append(f"[{cur}]format=gbrp,{lut_filter},format=yuv420p[clut]")
            else:
                fc_parts.append(
                    f"[{cur}]format=gbrp,split[lo][lg];"
                    f"[lg]{lut_filter}[lgl];"
                    f"[lgl][lo]blend=all_mode=normal:all_opacity={lut_strength:.4f},format=yuv420p[clut]"
                )
            cur = "clut"
            lut_applied = True
            applied.append("lut3d")
        else:
            fc_parts.append(f"[{cur}]format=yuv420p[vout]")
            cur = "vout"

        if cur != "vout":
            fc_parts.append(f"[{cur}]format=yuv420p[vout]")

        out_path = out_dir / "color_corrected.mp4"
        cmd = ["-i", str(src), "-filter_complex", ";".join(fc_parts), "-map", "[vout]"]
        if has_audio:
            cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "160k"]
        cmd += [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_path),
        ]
        _run_ffmpeg(cmd)
        out_info = _probe(out_path, "output")
        v = _video_stream(out_info) or {}
        return ToolOutput(
            files=[out_path],
            data={
                "filters_applied": applied,
                "lut_applied": lut_applied,
                "white_balance_shifts": wb_shifts,
                "width": int(v.get("width") or 0),
                "height": int(v.get("height") or 0),
                "output_duration_s": round(_duration_s(out_info), 4),
                "size_bytes": out_path.stat().st_size,
            },
        )


# ---------- 10. video-diff ----------


_SSIM_LINE_RE = re.compile(r"n:(\d+)\s+.*?All:([0-9.]+)")
_PSNR_LINE_RE = re.compile(r"n:(\d+)\s+.*?psnr_avg:([0-9.]+|inf)")


class VideoDiffTool(_FfmpegTool):
    name: ClassVar[str] = "video-diff"
    category: ClassVar[str] = "video"
    summary: ClassVar[str] = (
        "Compute per-frame SSIM and PSNR between two videos, write a JSON summary, and render a diff heatmap MP4."
    )
    inputs: ClassVar[dict[str, str]] = {"video_a": "video/*", "video_b": "video/*"}
    params_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "heatmap": {"type": "boolean", "default": True},
            "resize_to_first": {"type": "boolean", "default": True},
            "max_frames": {"type": "integer", "minimum": 1, "maximum": 10000},
        },
    }

    def validate(self, inputs: dict[str, Path], params: dict[str, Any]) -> None:
        _validate_params(params, self.params_schema)
        va = _require_input(inputs, "video_a", aliases=("clip_1", "a"))
        vb = _require_input(inputs, "video_b", aliases=("clip_2", "b"))
        for label, path in (("inputs.video_a", va), ("inputs.video_b", vb)):
            info = _probe(path, label)
            if _video_stream(info) is None:
                raise ToolInputError([{"path": label, "message": "input has no video stream"}])

    def run(self, inputs: dict[str, Path], params: dict[str, Any], out_dir: Path) -> ToolOutput:
        self.validate(inputs, params)
        va = _require_input(inputs, "video_a", aliases=("clip_1", "a"))
        vb = _require_input(inputs, "video_b", aliases=("clip_2", "b"))
        out_dir.mkdir(parents=True, exist_ok=True)

        info_a = _probe(va, "inputs.video_a")
        stream_a = _video_stream(info_a) or {}
        width = _ensure_even(int(stream_a.get("width") or 320))
        height = _ensure_even(int(stream_a.get("height") or 240))
        fps = max(1, round(_stream_fps(stream_a, 30.0)))

        heatmap = bool(params.get("heatmap", True))
        resize_to_first = bool(params.get("resize_to_first", True))
        max_frames = params.get("max_frames")

        b_norm = (
            f"scale={width}:{height},setsar=1,fps=fps={fps},format=yuv420p"
            if resize_to_first
            else f"setsar=1,fps=fps={fps},format=yuv420p"
        )
        a_norm = f"scale={width}:{height},setsar=1,fps=fps={fps},format=yuv420p"

        files: list[Path] = []
        with tempfile.TemporaryDirectory(prefix="video-diff-") as tmp:
            ssim_log = Path(tmp) / "ssim.log"
            psnr_log = Path(tmp) / "psnr.log"
            fc = (
                f"[0:v]{a_norm},split=2[a1][a2];"
                f"[1:v]{b_norm},split=2[b1][b2];"
                f"[a1][b1]ssim=stats_file={filter_path(ssim_log)}[s_out];"
                f"[a2][b2]psnr=stats_file={filter_path(psnr_log)}[p_out]"
            )
            cmd = ["-i", str(va), "-i", str(vb), "-filter_complex", fc, "-map", "[s_out]", "-map", "[p_out]"]
            if max_frames is not None:
                cmd += ["-frames:v", str(int(max_frames))]
            cmd += ["-shortest", "-f", "null", "-"]
            _run_ffmpeg(cmd)

            ssim_by_frame: dict[int, float] = {}
            if ssim_log.is_file():
                for line in ssim_log.read_text(encoding="utf-8", errors="replace").splitlines():
                    m = _SSIM_LINE_RE.search(line)
                    if m:
                        ssim_by_frame[int(m.group(1))] = float(m.group(2))

            psnr_by_frame: dict[int, float | None] = {}
            if psnr_log.is_file():
                for line in psnr_log.read_text(encoding="utf-8", errors="replace").splitlines():
                    m = _PSNR_LINE_RE.search(line)
                    if m:
                        raw = m.group(2)
                        psnr_by_frame[int(m.group(1))] = None if raw == "inf" else float(raw)

        frame_ids = sorted(set(ssim_by_frame) | set(psnr_by_frame))
        per_frame: list[dict[str, Any]] = []
        ssim_vals: list[float] = []
        finite_psnr: list[float] = []
        identical_frames = 0
        for fid in frame_ids:
            s = ssim_by_frame.get(fid)
            p = psnr_by_frame.get(fid)
            is_ident = (p is None and fid in psnr_by_frame) or (s is not None and s >= 0.999999)
            if is_ident:
                identical_frames += 1
            if s is not None:
                ssim_vals.append(s)
            if p is not None:
                finite_psnr.append(p)
            per_frame.append(
                {
                    "frame": fid,
                    "ssim": round(s, 6) if s is not None else None,
                    "psnr_db": round(p, 4) if p is not None else None,
                    "identical": is_ident,
                }
            )

        if heatmap:
            heatmap_path = out_dir / "diff_heatmap.mp4"
            hm_fc = (
                f"[0:v]{a_norm}[ha];"
                f"[1:v]{b_norm}[hb];"
                f"[ha][hb]blend=all_mode=difference,eq=contrast=4:saturation=2,format=yuv420p[vout]"
            )
            hm_cmd = ["-i", str(va), "-i", str(vb), "-filter_complex", hm_fc, "-map", "[vout]"]
            if max_frames is not None:
                hm_cmd += ["-frames:v", str(int(max_frames))]
            hm_cmd += [
                "-shortest",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(heatmap_path),
            ]
            _run_ffmpeg(hm_cmd)
            files.append(heatmap_path)

        summary: dict[str, Any] = {
            "frame_count": len(frame_ids),
            "identical_frames": identical_frames,
            "all_identical": bool(frame_ids) and identical_frames == len(frame_ids),
            "ssim_mean": round(sum(ssim_vals) / len(ssim_vals), 6) if ssim_vals else None,
            "ssim_min": round(min(ssim_vals), 6) if ssim_vals else None,
            "ssim_max": round(max(ssim_vals), 6) if ssim_vals else None,
            "psnr_mean_db": round(sum(finite_psnr) / len(finite_psnr), 4) if finite_psnr else None,
            "psnr_min_db": round(min(finite_psnr), 4) if finite_psnr else None,
            "per_frame": per_frame,
        }
        summary_path = out_dir / "diff_summary.json"
        summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        files.append(summary_path)
        return ToolOutput(files=files, data=summary)


# ---------- 11. safe-zone-check ----------

# Platform UI exclusion zones as fractional (x0, y0, x1, y1) rectangles on a 9:16 frame.
_PLATFORM_UNSAFE_ZONES: dict[str, list[dict[str, Any]]] = {
    "tiktok": [
        {"name": "top_nav", "box": (0.0, 0.0, 1.0, 0.12), "reason": "TikTok top navigation & Following/For You tabs"},
        {
            "name": "right_actions",
            "box": (0.84, 0.42, 1.0, 0.78),
            "reason": "TikTok profile, like, comment, share icons",
        },
        {"name": "bottom_caption", "box": (0.0, 0.78, 1.0, 1.0), "reason": "TikTok username, caption & audio ticker"},
    ],
    "reels": [
        {"name": "top_header", "box": (0.0, 0.0, 1.0, 0.13), "reason": "Instagram Reels camera & header bar"},
        {
            "name": "right_actions",
            "box": (0.83, 0.48, 1.0, 0.77),
            "reason": "Instagram Reels like, comment, share icons",
        },
        {
            "name": "bottom_caption",
            "box": (0.0, 0.77, 1.0, 1.0),
            "reason": "Instagram Reels handle, caption & audio bar",
        },
    ],
    "shorts": [
        {"name": "top_header", "box": (0.0, 0.0, 1.0, 0.11), "reason": "YouTube Shorts search & menu bar"},
        {
            "name": "right_actions",
            "box": (0.85, 0.45, 1.0, 0.80),
            "reason": "YouTube Shorts like, dislike, comment rail",
        },
        {"name": "bottom_title", "box": (0.0, 0.80, 1.0, 1.0), "reason": "YouTube Shorts channel, subscribe & title"},
    ],
    "all": [
        {
            "name": "top_ui",
            "box": (0.0, 0.0, 1.0, max(0.13, DEFAULT_SAFE_ZONE["top"])),
            "reason": "Combined top UI exclusion zone (TikTok/Reels/Shorts)",
        },
        {
            "name": "right_ui",
            "box": (min(0.83, 1.0 - DEFAULT_SAFE_ZONE["right"]), 0.42, 1.0, 0.77),
            "reason": "Combined right action rail (TikTok/Reels/Shorts)",
        },
        {
            "name": "bottom_ui",
            "box": (0.0, min(0.77, 1.0 - DEFAULT_SAFE_ZONE["bottom"]), 1.0, 1.0),
            "reason": "Combined bottom caption & controls zone (TikTok/Reels/Shorts)",
        },
    ],
}


def _boxes_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


class SafeZoneCheckTool(_FfmpegTool):
    name: ClassVar[str] = "safe-zone-check"
    category: ClassVar[str] = "video"
    summary: ClassVar[str] = (
        "Check TikTok/Reels/Shorts UI safe zones, detect content/text/faces in unsafe regions, and output overlay PNG."
    )
    inputs: ClassVar[dict[str, str]] = {"media": "video/*,image/*"}
    params_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "platform": {"type": "string", "enum": ["tiktok", "reels", "shorts", "all"], "default": "tiktok"},
            "sample_time_s": {"type": "number", "minimum": 0.0},
            "detect_faces": {"type": "boolean", "default": True},
            "detect_text": {"type": "boolean", "default": True},
        },
    }

    @staticmethod
    def _is_image(path: Path) -> bool:
        try:
            with Image.open(path) as img:
                img.verify()
            return True
        except Exception:  # noqa: BLE001
            return False

    def validate(self, inputs: dict[str, Path], params: dict[str, Any]) -> None:
        _validate_params(params, self.params_schema)
        src = _require_input(inputs, "media", aliases=("video", "image"))
        if not self._is_image(src):
            info = _probe(src, "inputs.media")
            if _video_stream(info) is None:
                raise ToolInputError(
                    [{"path": "inputs.media", "message": "input is neither a readable image nor video"}]
                )

    def _load_frame(self, src: Path, sample_time_s: float | None) -> tuple[Image.Image, float | None]:
        if self._is_image(src):
            with Image.open(src) as img:
                return img.convert("RGB"), None
        info = _probe(src, "inputs.media")
        dur = _duration_s(info)
        t = sample_time_s if sample_time_s is not None else (dur / 2.0 if dur > 0 else 0.0)
        if dur > 0:
            t = min(max(0.0, t), max(0.0, dur - 0.02))
        with tempfile.TemporaryDirectory(prefix="safe-zone-") as tmp:
            frame_png = Path(tmp) / "frame.png"
            _run_ffmpeg(["-ss", f"{t:.4f}", "-i", str(src), "-frames:v", "1", str(frame_png)])
            if not frame_png.is_file():
                raise RuntimeError("failed to extract frame for safe-zone check")
            with Image.open(frame_png) as img:
                return img.convert("RGB"), round(t, 4)

    @staticmethod
    def _detect_faces_optional(rgb: np.ndarray) -> tuple[list[tuple[int, int, int, int]], str | None]:
        if importlib.util.find_spec("cv2") is None:
            return [], None
        import cv2  # type: ignore[import-not-found]

        cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        if not cascade_path.is_file():
            return [], None
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        clf = cv2.CascadeClassifier(str(cascade_path))
        rects = clf.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(24, 24))
        boxes = [(int(x), int(y), int(x + w), int(y + h)) for (x, y, w, h) in rects]
        return boxes, "opencv_haar"

    @staticmethod
    def _detect_text_optional(img: Image.Image) -> tuple[list[tuple[int, int, int, int, str]], str | None]:
        if importlib.util.find_spec("pytesseract") is None or shutil.which("tesseract") is None:
            return [], None
        import pytesseract  # type: ignore[import-not-found]

        data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
        boxes: list[tuple[int, int, int, int, str]] = []
        for i, txt in enumerate(data.get("text") or []):
            word = str(txt or "").strip()
            conf = float(data["conf"][i]) if str(data["conf"][i]).lstrip("-").isdigit() else -1.0
            if word and conf >= 40:
                x, y, w, h = int(data["left"][i]), int(data["top"][i]), int(data["width"][i]), int(data["height"][i])
                boxes.append((x, y, x + w, y + h, word))
        return boxes, "pytesseract"

    @staticmethod
    def _detect_high_contrast_regions(rgb: np.ndarray, unsafe_rects: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Heuristic text/graphic contrast detector in unsafe regions when OCR is unavailable."""
        gray = (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]).astype(np.float32)
        gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
        gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
        edges = (gx + gy) > 60.0

        hits: list[dict[str, Any]] = []
        for region in unsafe_rects:
            x0, y0, x1, y1 = region["px_box"]
            crop = edges[y0:y1, x0:x1]
            if crop.size == 0:
                continue
            density = float(crop.mean())
            if density >= 0.03:
                ys, xs = np.nonzero(crop)
                bx0, by0 = x0 + int(xs.min()), y0 + int(ys.min())
                bx1, by1 = x0 + int(xs.max()) + 1, y0 + int(ys.max()) + 1
                hits.append(
                    {
                        "kind": "text_or_graphic",
                        "detector": "heuristic_edge_contrast",
                        "zone": region["name"],
                        "box": [bx0, by0, bx1, by1],
                        "edge_density": round(density, 4),
                    }
                )
        return hits

    def run(self, inputs: dict[str, Path], params: dict[str, Any], out_dir: Path) -> ToolOutput:
        self.validate(inputs, params)
        src = _require_input(inputs, "media", aliases=("video", "image"))
        out_dir.mkdir(parents=True, exist_ok=True)

        platform = str(params.get("platform", "tiktok"))
        detect_faces = bool(params.get("detect_faces", True))
        detect_text = bool(params.get("detect_text", True))
        sample_time = params.get("sample_time_s")
        frame, sampled_at = self._load_frame(src, float(sample_time) if sample_time is not None else None)
        w, h = frame.size
        rgb = np.asarray(frame, dtype=np.uint8)

        unsafe_defs = _PLATFORM_UNSAFE_ZONES[platform]
        unsafe_rects: list[dict[str, Any]] = []
        for u in unsafe_defs:
            fx0, fy0, fx1, fy1 = u["box"]
            px_box = (round(w * fx0), round(h * fy0), round(w * fx1), round(h * fy1))
            unsafe_rects.append({"name": u["name"], "reason": u["reason"], "px_box": px_box})

        top_cut = max(
            (r["px_box"][3] for r in unsafe_rects if r["px_box"][1] == 0 and r["px_box"][3] < h // 2), default=0
        )
        bottom_cut = min(
            (r["px_box"][1] for r in unsafe_rects if r["px_box"][3] == h and r["px_box"][1] > h // 2), default=h
        )
        right_cut = min(
            (r["px_box"][0] for r in unsafe_rects if r["px_box"][2] == w and r["px_box"][0] > w // 2), default=w
        )
        safe_box_px = [0, top_cut, right_cut, bottom_cut]

        detections: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        detectors_used: list[str] = []

        if detect_faces:
            face_boxes, face_det = self._detect_faces_optional(rgb)
            if face_det:
                detectors_used.append(face_det)
            for fb in face_boxes:
                for u in unsafe_rects:
                    if _boxes_overlap(fb, u["px_box"]):
                        item = {"kind": "face", "detector": face_det, "zone": u["name"], "box": list(fb)}
                        detections.append(item)
                        warnings.append(
                            {
                                "zone": u["name"],
                                "kind": "face",
                                "message": f"Face detected inside unsafe zone '{u['name']}' ({u['reason']}).",
                                "box": list(fb),
                            }
                        )

        if detect_text:
            ocr_boxes, ocr_det = self._detect_text_optional(frame)
            if ocr_det:
                detectors_used.append(ocr_det)
                for x0, y0, x1, y1, word in ocr_boxes:
                    tb = (x0, y0, x1, y1)
                    for u in unsafe_rects:
                        if _boxes_overlap(tb, u["px_box"]):
                            detections.append(
                                {"kind": "text", "detector": ocr_det, "zone": u["name"], "box": list(tb), "text": word}
                            )
                            warnings.append(
                                {
                                    "zone": u["name"],
                                    "kind": "text",
                                    "message": f"Text {word!r} overlaps unsafe zone '{u['name']}' ({u['reason']}).",
                                    "box": list(tb),
                                }
                            )
            else:
                detectors_used.append("heuristic_edge_contrast")
                for hit in self._detect_high_contrast_regions(rgb, unsafe_rects):
                    detections.append(hit)
                    u_reason = next((u["reason"] for u in unsafe_rects if u["name"] == hit["zone"]), hit["zone"])
                    warnings.append(
                        {
                            "zone": hit["zone"],
                            "kind": hit["kind"],
                            "message": (
                                f"High-contrast text/graphic activity (density {hit['edge_density']:.1%}) "
                                f"inside unsafe zone '{hit['zone']}' ({u_reason})."
                            ),
                            "box": hit["box"],
                        }
                    )

        # Render overlay PNG
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        font_sz = max(12, min(28, w // 32))
        font: Any = ImageFont.truetype(str(FONT_PATH), font_sz) if FONT_PATH.is_file() else ImageFont.load_default()
        for u in unsafe_rects:
            x0, y0, x1, y1 = u["px_box"]
            draw.rectangle([x0, y0, x1, y1], fill=(220, 38, 38, 90), outline=(239, 68, 68, 220), width=2)
            draw.text((x0 + 6, y0 + 6), u["name"].upper(), font=font, fill=(255, 255, 255, 230))
        draw.rectangle(safe_box_px, outline=(34, 197, 94, 240), width=3)
        for det in detections:
            draw.rectangle(det["box"], outline=(250, 204, 21, 255), width=3)

        composed = Image.alpha_composite(frame.convert("RGBA"), overlay).convert("RGB")
        out_path = out_dir / "safe_zone_overlay.png"
        composed.save(out_path, format="PNG")

        return ToolOutput(
            files=[out_path],
            data={
                "platform": platform,
                "width": w,
                "height": h,
                "sampled_at_s": sampled_at,
                "safe_box": safe_box_px,
                "unsafe_regions": [
                    {"name": u["name"], "box": list(u["px_box"]), "reason": u["reason"]} for u in unsafe_rects
                ],
                "detectors": detectors_used,
                "detections": detections,
                "warnings": warnings,
                "ok": len(warnings) == 0,
            },
        )
