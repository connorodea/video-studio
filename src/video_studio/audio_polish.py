"""Audio polish: EBU R128 loudness normalization, process-isolated speech denoise, and waveform overlay."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sqlalchemy.orm import Session

from video_studio import ingest
from video_studio.db import Job, Upload
from video_studio.render import cpu_limits

_SAFE_ENV_KEYS = ("PATH", "TMPDIR", "LANG", "LC_ALL", "HOME")
_DEFAULT_SAFE_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_UNSAFE_FILTER_PATH_CHARS = frozenset({";", "[", "]", ",", "'", '"', "\n", "\r", "\x00", "="})
_SILENCE_FLOOR_LUFS = -70.0
_FFMPEG_THREADS = ("-threads", "2")
_VALID_WAVEFORM_MODES = frozenset({"line", "p2p", "cline", "point"})
_VALID_WAVEFORM_POSITIONS = frozenset({"bottom", "center", "top"})
_VALID_WAVEFORM_FPS = frozenset({24, 25, 30, 60})
_VALID_DENOISE_BACKENDS = frozenset({"auto", "rnnoise", "fft", "nlmeans"})


class AudioPolishError(RuntimeError):
    """Raised on missing input media, unsafe filter arguments, or FFmpeg/FFprobe failures."""


class TenantMediaNotFoundError(LookupError):
    """Raised with 404 semantics when a media path or DB resource violates tenant isolation."""


def _scrubbed_env() -> dict[str, str]:
    """Minimal environment for FFmpeg/FFprobe subprocesses so host secrets never leak."""
    env = {key: val for key in _SAFE_ENV_KEYS if (val := os.environ.get(key))}
    env.setdefault("PATH", _DEFAULT_SAFE_PATH)
    return env


def _binary(name: Literal["ffmpeg", "ffprobe"]) -> str:
    exe = shutil.which(name, path=_scrubbed_env().get("PATH"))
    if not exe:
        raise AudioPolishError(f"{name} is not installed")
    return exe


def _run_media_cmd(cmd: list[str], *, timeout_s: int) -> subprocess.CompletedProcess[str]:
    """Run FFmpeg/FFprobe in a new session with scrubbed env, stdin closed, wall timeout, and Linux RLIMIT_CPU."""
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
        preexec_fn=cpu_limits(timeout_s),
        env=_scrubbed_env(),
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        proc.communicate()
        raise AudioPolishError(f"{Path(cmd[0]).name} timed out after {timeout_s}s") from exc

    if proc.returncode != 0:
        tail = stderr[-1800:].strip()
        raise AudioPolishError(f"{Path(cmd[0]).name} failed (exit {proc.returncode}): {tail}")
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def _require_input_file(path: Path) -> Path:
    candidate = Path(path)
    try:
        is_reg = candidate.is_file()
    except OSError as exc:
        raise AudioPolishError(f"cannot access input media: {candidate.name}") from exc
    if not is_reg:
        raise AudioPolishError(f"input media file not found: {candidate}")
    return candidate


@contextmanager
def _atomic_sibling_path(dst_path: Path) -> Iterator[Path]:
    dst = Path(dst_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    suffix = dst.suffix or ".tmp"
    fd, raw_tmp = tempfile.mkstemp(prefix=f".{dst.stem}.", suffix=suffix, dir=str(dst.parent))
    os.close(fd)
    tmp = Path(raw_tmp)
    try:
        yield tmp
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)


def _probe_json(media_path: Path, *, timeout_s: int = 60) -> dict[str, Any]:
    checked = _require_input_file(media_path)
    proc = _run_media_cmd(
        [
            _binary("ffprobe"),
            "-hide_banner",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-probesize",
            "50M",
            "-analyzeduration",
            "20M",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(checked),
        ],
        timeout_s=timeout_s,
    )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise AudioPolishError("ffprobe returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise AudioPolishError("ffprobe JSON root must be an object")
    return payload


def _probe_duration_ms(media_path: Path, *, timeout_s: int = 60) -> int:
    data = _probe_json(media_path, timeout_s=timeout_s)
    candidates: list[float] = []
    fmt_dur = (data.get("format") or {}).get("duration")
    if fmt_dur is not None:
        try:
            val = float(fmt_dur)
            if math.isfinite(val) and val > 0:
                candidates.append(val)
        except (TypeError, ValueError):
            pass
    for stream in data.get("streams") or ():
        s_dur = stream.get("duration")
        if s_dur is not None:
            try:
                val = float(s_dur)
                if math.isfinite(val) and val > 0:
                    candidates.append(val)
            except (TypeError, ValueError):
                continue
    if not candidates:
        raise AudioPolishError(f"could not determine media duration for {Path(media_path).name}")
    return round(max(candidates) * 1000.0)


@dataclass(frozen=True)
class LoudnessMeasurement:
    input_i: float
    input_tp: float
    input_lra: float
    input_thresh: float
    target_offset: float
    is_silent: bool

    def within_tolerance(self, target_i: float = -14.0, tolerance_lu: float = 1.0) -> bool:
        if self.is_silent or tolerance_lu < 0:
            return False
        if not (math.isfinite(self.input_i) and math.isfinite(target_i) and math.isfinite(tolerance_lu)):
            return False
        return abs(self.input_i - target_i) <= tolerance_lu


@dataclass(frozen=True)
class LoudnessResult:
    before: LoudnessMeasurement
    after: LoudnessMeasurement
    target_i: float
    tolerance_lu: float
    passed: bool


def _parse_loudnorm_float(raw: Any, *, fallback: float) -> tuple[float, bool]:
    if raw is None:
        return fallback, False
    try:
        value = float(str(raw).strip())
    except ValueError:
        return fallback, False
    if not math.isfinite(value):
        return fallback, False
    return value, True


def _extract_loudnorm_json(stderr: str) -> dict[str, Any]:
    matches = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr, flags=re.DOTALL)
    if not matches:
        raise AudioPolishError("ffmpeg loudnorm did not emit a measurement JSON block")
    try:
        parsed = json.loads(matches[-1])
    except json.JSONDecodeError as exc:
        raise AudioPolishError("ffmpeg loudnorm emitted malformed JSON") from exc
    if not isinstance(parsed, dict):
        raise AudioPolishError("ffmpeg loudnorm JSON block is not an object")
    return parsed


def measure_loudness(
    media_path: Path,
    *,
    target_i: float = -14.0,
    target_tp: float = -1.5,
    target_lra: float = 11.0,
    timeout_s: int = 120,
) -> LoudnessMeasurement:
    """Run Pass 1 EBU R128 integrated loudness measurement via process-isolated FFmpeg."""
    checked = _require_input_file(media_path)
    af = f"loudnorm=I={target_i:.2f}:TP={target_tp:.2f}:LRA={target_lra:.2f}:print_format=json"
    proc = _run_media_cmd(
        [
            _binary("ffmpeg"),
            "-nostdin",
            "-hide_banner",
            "-protocol_whitelist",
            "file",
            "-i",
            str(checked),
            "-vn",
            *_FFMPEG_THREADS,
            "-af",
            af,
            "-f",
            "null",
            "-",
        ],
        timeout_s=timeout_s,
    )
    payload = _extract_loudnorm_json(proc.stderr)
    input_i, ok_i = _parse_loudnorm_float(payload.get("input_i"), fallback=_SILENCE_FLOOR_LUFS)
    input_tp, ok_tp = _parse_loudnorm_float(payload.get("input_tp"), fallback=_SILENCE_FLOOR_LUFS)
    input_lra, _ = _parse_loudnorm_float(payload.get("input_lra"), fallback=0.0)
    input_thresh, _ = _parse_loudnorm_float(payload.get("input_thresh"), fallback=_SILENCE_FLOOR_LUFS)
    target_offset, _ = _parse_loudnorm_float(payload.get("target_offset"), fallback=0.0)

    is_silent = (not ok_i) or (input_i <= _SILENCE_FLOOR_LUFS) or (not ok_tp and input_tp <= _SILENCE_FLOOR_LUFS)
    if is_silent:
        return LoudnessMeasurement(
            input_i=_SILENCE_FLOOR_LUFS,
            input_tp=_SILENCE_FLOOR_LUFS,
            input_lra=0.0,
            input_thresh=_SILENCE_FLOOR_LUFS,
            target_offset=0.0,
            is_silent=True,
        )
    return LoudnessMeasurement(
        input_i=round(input_i, 4),
        input_tp=round(input_tp, 4),
        input_lra=round(max(0.0, input_lra), 4),
        input_thresh=round(input_thresh, 4),
        target_offset=round(target_offset, 4),
        is_silent=False,
    )


def _audio_output_args(dst_path: Path, sample_rate: int) -> list[str]:
    suffix = dst_path.suffix.lower()
    if suffix == ".wav":
        return ["-vn", "-c:a", "pcm_s16le", "-ar", str(sample_rate)]
    if suffix in (".mp4", ".mov"):
        return ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", str(sample_rate), "-movflags", "+faststart"]
    if suffix == ".m4a":
        return ["-vn", "-c:a", "aac", "-b:a", "192k", "-ar", str(sample_rate), "-movflags", "+faststart"]
    raise AudioPolishError(f"unsupported audio polish output format: {dst_path.suffix}")


def _encode_with_af(
    src_path: Path,
    out_path: Path,
    *,
    af: str,
    sample_rate: int,
    timeout_s: int,
) -> None:
    encode_args = _audio_output_args(out_path, sample_rate)
    _run_media_cmd(
        [
            _binary("ffmpeg"),
            "-nostdin",
            "-hide_banner",
            "-y",
            "-protocol_whitelist",
            "file",
            "-i",
            str(src_path),
            *_FFMPEG_THREADS,
            "-af",
            af,
            *encode_args,
            str(out_path),
        ],
        timeout_s=timeout_s,
    )


def normalize_loudness(
    src_path: Path,
    dst_path: Path,
    *,
    target_i: float = -14.0,
    target_tp: float = -1.5,
    target_lra: float = 11.0,
    tolerance_lu: float = 1.0,
    sample_rate: int = 48000,
    timeout_s: int = 180,
) -> LoudnessResult:
    """Two-pass EBU R128 loudness normalization to target_i (+/- tolerance_lu) with true-peak ceiling."""
    if tolerance_lu <= 0 or not math.isfinite(tolerance_lu):
        raise ValueError("tolerance_lu must be a positive finite number")
    if sample_rate < 8000:
        raise ValueError("sample_rate must be >= 8000")
    checked_src = _require_input_file(src_path)
    dst = Path(dst_path)
    _audio_output_args(dst, sample_rate)

    before = measure_loudness(
        checked_src,
        target_i=target_i,
        target_tp=target_tp,
        target_lra=target_lra,
        timeout_s=timeout_s,
    )
    if before.is_silent:
        with _atomic_sibling_path(dst) as tmp_out:
            _encode_with_af(checked_src, tmp_out, af="anull", sample_rate=sample_rate, timeout_s=timeout_s)
        after_silent = measure_loudness(
            dst,
            target_i=target_i,
            target_tp=target_tp,
            target_lra=target_lra,
            timeout_s=timeout_s,
        )
        return LoudnessResult(
            before=before,
            after=after_silent,
            target_i=target_i,
            tolerance_lu=tolerance_lu,
            passed=False,
        )

    af_linear = (
        f"loudnorm=I={target_i:.2f}:TP={target_tp:.2f}:LRA={target_lra:.2f}"
        f":measured_I={before.input_i:.4f}:measured_TP={before.input_tp:.4f}"
        f":measured_LRA={before.input_lra:.4f}:measured_thresh={before.input_thresh:.4f}"
        f":offset={before.target_offset:.4f}:linear=true"
    )
    with _atomic_sibling_path(dst) as tmp_out:
        _encode_with_af(checked_src, tmp_out, af=af_linear, sample_rate=sample_rate, timeout_s=timeout_s)
        after = measure_loudness(
            tmp_out,
            target_i=target_i,
            target_tp=target_tp,
            target_lra=target_lra,
            timeout_s=timeout_s,
        )
        if not after.is_silent and not after.within_tolerance(target_i, tolerance_lu):
            af_dynamic = f"loudnorm=I={target_i:.2f}:TP={target_tp:.2f}:LRA={target_lra:.2f}:linear=false"
            _encode_with_af(checked_src, tmp_out, af=af_dynamic, sample_rate=sample_rate, timeout_s=timeout_s)
            after = measure_loudness(
                tmp_out,
                target_i=target_i,
                target_tp=target_tp,
                target_lra=target_lra,
                timeout_s=timeout_s,
            )
        if not after.is_silent and not after.within_tolerance(target_i, tolerance_lu):
            delta_db = max(-30.0, min(30.0, target_i - after.input_i))
            tp_linear = min(0.99, 10.0 ** (target_tp / 20.0))
            with _atomic_sibling_path(tmp_out) as trimmed_tmp:
                af_trim = f"volume={delta_db:.4f}dB,alimiter=limit={tp_linear:.6f}:level=disabled"
                _encode_with_af(tmp_out, trimmed_tmp, af=af_trim, sample_rate=sample_rate, timeout_s=timeout_s)
            after = measure_loudness(
                tmp_out,
                target_i=target_i,
                target_tp=target_tp,
                target_lra=target_lra,
                timeout_s=timeout_s,
            )

    return LoudnessResult(
        before=before,
        after=after,
        target_i=target_i,
        tolerance_lu=tolerance_lu,
        passed=after.within_tolerance(target_i, tolerance_lu),
    )


def update_verify_json(verify_path: Path, result: LoudnessResult) -> dict[str, Any]:
    """Atomically write or merge the loudnorm block into verify.json while preserving existing keys."""
    target = Path(verify_path)
    existing: dict[str, Any] = {}
    if target.exists():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AudioPolishError(f"failed to read existing verify.json: {target.name}") from exc
        if not isinstance(loaded, dict):
            raise AudioPolishError("verify.json root must be a JSON object")
        existing = dict(loaded)

    existing["loudnorm"] = {
        "target_lufs": result.target_i,
        "tolerance_lu": result.tolerance_lu,
        "measured_input_i_lufs": result.before.input_i,
        "measured_output_i_lufs": result.after.input_i,
        "output_true_peak_dbtp": result.after.input_tp,
        "output_lra_lu": result.after.input_lra,
        "is_silent": result.after.is_silent,
        "within_tolerance": result.passed,
    }
    with _atomic_sibling_path(target) as tmp_json:
        tmp_json.write_text(json.dumps(existing, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return existing


@dataclass(frozen=True)
class DenoiseConfig:
    backend: Literal["auto", "rnnoise", "fft", "nlmeans"] = "auto"
    rnnoise_model_path: Path | None = None
    noise_floor_db: float = -25.0
    mix: float = 1.0
    highpass_hz: int = 80

    def __post_init__(self) -> None:
        if self.backend not in _VALID_DENOISE_BACKENDS:
            raise ValueError(f"unsupported denoise backend: {self.backend}")
        if not math.isfinite(self.noise_floor_db) or not (-80.0 <= self.noise_floor_db <= -20.0):
            raise ValueError("noise_floor_db must be within [-80.0, -20.0]")
        if not math.isfinite(self.mix) or not (0.0 < self.mix <= 1.0):
            raise ValueError("mix must be within (0.0, 1.0]")
        if not (20 <= self.highpass_hz <= 400):
            raise ValueError("highpass_hz must be within [20, 400]")


@dataclass(frozen=True)
class DenoiseResult:
    backend_used: Literal["rnnoise", "fft", "nlmeans"]
    output_path: Path
    duration_ms: int


def _escape_rnnoise_model_path(model_path: Path | None) -> str:
    if model_path is None:
        raise AudioPolishError("rnnoise backend requires an existing rnnoise_model_path")
    raw_str = os.fspath(model_path)
    if any(ch in _UNSAFE_FILTER_PATH_CHARS for ch in raw_str):
        raise AudioPolishError("rnnoise_model_path contains unsafe filtergraph characters")
    candidate = Path(raw_str).resolve()
    if not candidate.is_file():
        raise AudioPolishError(f"rnnoise model file not found: {candidate.name}")
    resolved_str = str(candidate)
    if any(ch in _UNSAFE_FILTER_PATH_CHARS for ch in resolved_str):
        raise AudioPolishError("resolved rnnoise_model_path contains unsafe filtergraph characters")
    return resolved_str.replace("\\", "\\\\").replace(":", "\\:").replace(" ", "\\ ")


_DEFAULT_DENOISE_CONFIG = DenoiseConfig()


def denoise_audio(
    src_path: Path,
    dst_path: Path,
    *,
    config: DenoiseConfig = _DEFAULT_DENOISE_CONFIG,
    sample_rate: int = 48000,
    timeout_s: int = 180,
) -> DenoiseResult:
    """Run speech noise removal in a scrubbed, process-isolated FFmpeg subprocess."""
    if sample_rate < 8000:
        raise ValueError("sample_rate must be >= 8000")
    checked_src = _require_input_file(src_path)
    dst = Path(dst_path)
    _audio_output_args(dst, sample_rate)

    if config.backend == "rnnoise" or (config.backend == "auto" and config.rnnoise_model_path is not None):
        backend_used: Literal["rnnoise", "fft", "nlmeans"] = "rnnoise"
        escaped_model = _escape_rnnoise_model_path(config.rnnoise_model_path)
        af = f"highpass=f={config.highpass_hz},arnndn=m={escaped_model}:mix={config.mix:.4f}"
    elif config.backend == "nlmeans":
        backend_used = "nlmeans"
        af = f"highpass=f={config.highpass_hz},anlmdn"
    else:
        backend_used = "fft"
        af = f"highpass=f={config.highpass_hz},afftdn=nf={config.noise_floor_db:.2f}:nt=w:om=o"

    with _atomic_sibling_path(dst) as tmp_out:
        _encode_with_af(checked_src, tmp_out, af=af, sample_rate=sample_rate, timeout_s=timeout_s)

    duration_ms = _probe_duration_ms(dst, timeout_s=min(timeout_s, 60))
    return DenoiseResult(backend_used=backend_used, output_path=dst, duration_ms=duration_ms)


@dataclass(frozen=True)
class WaveformOverlayConfig:
    width: int = 960
    height: int = 220
    mode: Literal["line", "p2p", "cline", "point"] = "cline"
    color_hex: str = "#38BDF8"
    opacity: float = 0.90
    position: Literal["bottom", "center", "top"] = "bottom"
    margin_y: int = 260
    fps: int = 30

    def __post_init__(self) -> None:
        if self.width < 16 or self.width % 2 != 0:
            raise ValueError("waveform width must be a positive even integer >= 16")
        if self.height < 16 or self.height % 2 != 0:
            raise ValueError("waveform height must be a positive even integer >= 16")
        if self.mode not in _VALID_WAVEFORM_MODES:
            raise ValueError(f"unsupported waveform mode: {self.mode}")
        if not _HEX_COLOR_RE.fullmatch(self.color_hex):
            raise ValueError("color_hex must match ^#[0-9A-Fa-f]{6}$")
        if not math.isfinite(self.opacity) or not (0.0 < self.opacity <= 1.0):
            raise ValueError("opacity must be within (0.0, 1.0]")
        if self.position not in _VALID_WAVEFORM_POSITIONS:
            raise ValueError(f"unsupported waveform position: {self.position}")
        if self.margin_y < 0:
            raise ValueError("margin_y must be >= 0")
        if self.fps not in _VALID_WAVEFORM_FPS:
            raise ValueError(f"fps must be one of {sorted(_VALID_WAVEFORM_FPS)}")


@dataclass(frozen=True)
class AudioPolishRenderReport:
    output_mp4: Path
    width: int
    height: int
    fps: int
    video_codec: str
    audio_codec: str
    input_duration_ms: int
    output_duration_ms: int
    loudness: LoudnessResult | None
    denoise: DenoiseResult | None
    verify_json_path: Path | None


def _background_source_spec(path: Path) -> tuple[Literal["image", "video"], str]:
    checked = _require_input_file(path)
    try:
        img_family = ingest.sniff_image(checked)
        return "image", ingest.IMAGE_DEMUXERS[img_family]
    except ingest.UploadRejected:
        pass
    try:
        vid_family = ingest.sniff(checked)
        return "video", ingest.FAMILY_DEMUXERS[vid_family]
    except ingest.UploadRejected as exc:
        raise AudioPolishError(f"unsupported background media format: {checked.name}") from exc


_DEFAULT_WAVEFORM_CONFIG = WaveformOverlayConfig()


def render_waveform_video(
    audio_path: Path,
    out_mp4_path: Path,
    *,
    background_video_or_image: Path | None = None,
    background_hex: str = "#0B1020",
    video_width: int = 1080,
    video_height: int = 1920,
    waveform: WaveformOverlayConfig = _DEFAULT_WAVEFORM_CONFIG,
    normalize: bool = True,
    denoise: DenoiseConfig | None = None,
    verify_json_path: Path | None = None,
    timeout_s: int = 240,
) -> AudioPolishRenderReport:
    """Render an audio-led H.264/AAC MP4 with composited waveform overlay and optional denoise + -14 LUFS norm."""
    if not _HEX_COLOR_RE.fullmatch(background_hex):
        raise ValueError("background_hex must match ^#[0-9A-Fa-f]{6}$")
    if video_width < 64 or video_width % 2 != 0 or video_height < 64 or video_height % 2 != 0:
        raise ValueError("video_width and video_height must be positive even integers >= 64")
    if waveform.width > video_width or waveform.height > video_height:
        raise ValueError("waveform dimensions must not exceed video dimensions")

    checked_audio = _require_input_file(audio_path)
    bg_spec: tuple[Literal["image", "video"], str] | None = None
    if background_video_or_image is not None:
        bg_spec = _background_source_spec(background_video_or_image)

    input_duration_ms = _probe_duration_ms(checked_audio, timeout_s=min(timeout_s, 60))
    duration_s = max(0.1, input_duration_ms / 1000.0)

    out_mp4 = Path(out_mp4_path)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)

    x_pos = (video_width - waveform.width) // 2
    if waveform.position == "bottom":
        y_pos = max(0, min(video_height - waveform.height, video_height - waveform.height - waveform.margin_y))
    elif waveform.position == "top":
        y_pos = max(0, min(video_height - waveform.height, waveform.margin_y))
    else:
        y_pos = (video_height - waveform.height) // 2

    bg_rrggbb = background_hex.lstrip("#").upper()
    wf_rrggbb = waveform.color_hex.lstrip("#").upper()

    with tempfile.TemporaryDirectory(prefix=".audio_polish_", dir=str(out_mp4.parent)) as raw_tmp_dir:
        tmp_dir = Path(raw_tmp_dir)
        working_audio = checked_audio
        denoise_res: DenoiseResult | None = None
        if denoise is not None:
            denoised_wav = tmp_dir / "denoised.wav"
            denoise_res = denoise_audio(
                working_audio,
                denoised_wav,
                config=denoise,
                sample_rate=48000,
                timeout_s=timeout_s,
            )
            working_audio = denoised_wav

        initial_before: LoudnessMeasurement | None = None
        if normalize:
            initial_before = measure_loudness(working_audio, timeout_s=min(timeout_s, 120))
            norm_wav = tmp_dir / "normalized.wav"
            normalize_loudness(working_audio, norm_wav, sample_rate=48000, timeout_s=timeout_s)
            working_audio = norm_wav

        if bg_spec is None:
            bg_input_args = [
                "-f",
                "lavfi",
                "-i",
                f"color=c=0x{bg_rrggbb}:s={video_width}x{video_height}:r={waveform.fps}:d={duration_s:.6f}",
            ]
            bg_chain = "[0:v]format=rgba[bg]"
        else:
            bg_kind, bg_demuxer = bg_spec
            assert background_video_or_image is not None
            if bg_kind == "image":
                bg_input_args = [
                    "-protocol_whitelist",
                    "file",
                    "-loop",
                    "1",
                    "-framerate",
                    str(waveform.fps),
                    "-f",
                    bg_demuxer,
                    "-i",
                    str(background_video_or_image),
                ]
            else:
                bg_input_args = [
                    "-protocol_whitelist",
                    "file",
                    "-stream_loop",
                    "-1",
                    "-f",
                    bg_demuxer,
                    "-i",
                    str(background_video_or_image),
                ]
            bg_chain = (
                f"[0:v]scale={video_width}:{video_height}:force_original_aspect_ratio=increase,"
                f"crop={video_width}:{video_height},fps={waveform.fps},setsar=1,"
                f"trim=duration={duration_s:.6f},setpts=PTS-STARTPTS,format=rgba[bg]"
            )

        filter_complex = (
            f"{bg_chain};"
            f"[1:a]aformat=channel_layouts=mono,"
            f"showwaves=s={waveform.width}x{waveform.height}:mode={waveform.mode}"
            f":rate={waveform.fps}:colors=0x{wf_rrggbb}@{waveform.opacity:.4f}:draw=full,format=rgba[wf];"
            f"[bg][wf]overlay=x={x_pos}:y={y_pos}:shortest=1,format=yuv420p[v]"
        )

        rendered_mp4 = tmp_dir / "rendered.mp4"
        _run_media_cmd(
            [
                _binary("ffmpeg"),
                "-nostdin",
                "-hide_banner",
                "-y",
                *bg_input_args,
                "-protocol_whitelist",
                "file",
                "-i",
                str(working_audio),
                "-filter_complex",
                filter_complex,
                "-map",
                "[v]",
                "-map",
                "1:a",
                "-t",
                f"{duration_s:.6f}",
                *_FFMPEG_THREADS,
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-r",
                str(waveform.fps),
                "-color_primaries",
                "bt709",
                "-color_trc",
                "bt709",
                "-colorspace",
                "bt709",
                "-color_range",
                "tv",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-ar",
                "48000",
                "-movflags",
                "+faststart",
                str(rendered_mp4),
            ],
            timeout_s=timeout_s,
        )

        loudness_res: LoudnessResult | None = None
        if normalize:
            assert initial_before is not None
            mp4_after = measure_loudness(rendered_mp4, timeout_s=min(timeout_s, 120))
            if not mp4_after.is_silent and not mp4_after.within_tolerance(-14.0, 1.0):
                mp4_renorm = normalize_loudness(
                    rendered_mp4,
                    rendered_mp4,
                    sample_rate=48000,
                    timeout_s=timeout_s,
                )
                mp4_after = mp4_renorm.after
            loudness_res = LoudnessResult(
                before=initial_before,
                after=mp4_after,
                target_i=-14.0,
                tolerance_lu=1.0,
                passed=mp4_after.within_tolerance(-14.0, 1.0),
            )

        probe_data = _probe_json(rendered_mp4, timeout_s=min(timeout_s, 60))
        v_stream = next((s for s in probe_data.get("streams", []) if s.get("codec_type") == "video"), None)
        a_stream = next((s for s in probe_data.get("streams", []) if s.get("codec_type") == "audio"), None)
        if v_stream is None or a_stream is None:
            raise AudioPolishError("rendered MP4 is missing video or audio stream")

        video_codec = str(v_stream.get("codec_name") or "")
        audio_codec = str(a_stream.get("codec_name") or "")
        probed_w = int(v_stream.get("width") or 0)
        probed_h = int(v_stream.get("height") or 0)
        output_duration_ms = _probe_duration_ms(rendered_mp4, timeout_s=min(timeout_s, 60))

        if video_codec != "h264" or audio_codec != "aac":
            raise AudioPolishError(f"unexpected rendered codecs: video={video_codec} audio={audio_codec}")
        if (probed_w, probed_h) != (video_width, video_height):
            raise AudioPolishError(f"unexpected rendered dimensions: {probed_w}x{probed_h}")
        if abs(output_duration_ms - input_duration_ms) > 150:
            raise AudioPolishError(
                f"rendered MP4 duration {output_duration_ms}ms drifted from input {input_duration_ms}ms"
            )

        os.replace(rendered_mp4, out_mp4)

    verified_out: Path | None = None
    if verify_json_path is not None:
        verified_out = Path(verify_json_path)
        if loudness_res is None:
            measured = measure_loudness(out_mp4, timeout_s=min(timeout_s, 120))
            loudness_res = LoudnessResult(
                before=measured,
                after=measured,
                target_i=-14.0,
                tolerance_lu=1.0,
                passed=measured.within_tolerance(-14.0, 1.0),
            )
        update_verify_json(verified_out, loudness_res)

    return AudioPolishRenderReport(
        output_mp4=out_mp4,
        width=probed_w,
        height=probed_h,
        fps=waveform.fps,
        video_codec=video_codec,
        audio_codec=audio_codec,
        input_duration_ms=input_duration_ms,
        output_duration_ms=output_duration_ms,
        loudness=loudness_res,
        denoise=denoise_res,
        verify_json_path=verified_out,
    )


def resolve_tenant_media_path(
    storage_root: Path,
    tenant_id: uuid.UUID,
    relative_path: str | Path,
    *,
    session: Session | None = None,
    job_id: uuid.UUID | None = None,
    upload_id: uuid.UUID | None = None,
    must_exist: bool = False,
) -> Path:
    """Resolve a tenant-scoped media path with 404 semantics for DB or filesystem escapes."""
    if not isinstance(tenant_id, uuid.UUID):
        raise TenantMediaNotFoundError("resource not found")

    if session is not None:
        if job_id is not None:
            job = session.get(Job, job_id)
            if job is None or job.tenant_id != tenant_id:
                raise TenantMediaNotFoundError("resource not found")
        if upload_id is not None:
            upload = session.get(Upload, upload_id)
            if upload is None or upload.tenant_id != tenant_id or upload.deleted_at is not None:
                raise TenantMediaNotFoundError("resource not found")

    rel_str = os.fspath(relative_path)
    if not isinstance(rel_str, str) or "\x00" in rel_str or not rel_str.strip():
        raise TenantMediaNotFoundError("resource not found")

    rel = Path(rel_str)
    if rel.is_absolute():
        raise TenantMediaNotFoundError("resource not found")

    tenant_root = (Path(storage_root).resolve() / str(tenant_id)).resolve()
    try:
        candidate = (tenant_root / rel).resolve()
    except OSError as exc:
        raise TenantMediaNotFoundError("resource not found") from exc

    if candidate == tenant_root or not candidate.is_relative_to(tenant_root):
        raise TenantMediaNotFoundError("resource not found")
    if must_exist and not candidate.is_file():
        raise TenantMediaNotFoundError("resource not found")
    return candidate
