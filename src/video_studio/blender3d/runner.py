"""Headless Blender runner, TV-range bt709 FFmpeg encoder, movie QA checker, and breakdown wipe reel.

Blender is GPL-3.0-or-later and is invoked strictly as an external headless subprocess
(`blender -b --factory-startup --python <script> -- <args>`) via `proc.run_bounded` with
`media_timeout`. `bpy` is never imported into the Video Studio process.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageDraw

from video_studio import proc
from video_studio.agentic_director.audio_qc import media_timeout
from video_studio.blender3d.loop_math import (
    LoopFramePlan,
    SeamCheckResult,
    build_loop_frame_plan,
    compare_images_rgb,
    evaluate_seam,
)
from video_studio.blender3d.script_gen import frame_filename, write_scene_bundle
from video_studio.blender3d.spec import AspectRatio, ComputeTarget, ShotSpec
from video_studio.config import Settings, get_settings

DEFAULT_MACOS_BLENDER = Path("/Applications/Blender.app/Contents/MacOS/Blender")
DEFAULT_LOCAL_BIN_BLENDER = Path.home() / ".local" / "bin" / "blender"
BLENDER_LICENSE = "GPL-3.0-or-later (external headless subprocess only)"
BREAKDOWN_PASSES: tuple[str, ...] = ("solid", "wireframe", "lighting", "final")
BREAKDOWN_LABELS: dict[str, str] = {
    "solid": "01 SOLID GEOMETRY",
    "wireframe": "02 WIREFRAME",
    "lighting": "03 LIGHTING ONLY",
    "final": "04 FINAL",
}


class BlenderRenderError(RuntimeError):
    """Raised when headless Blender execution, encoding, or QA verification fails."""


class BlenderUnavailableError(BlenderRenderError):
    """Raised when no usable headless Blender binary is found on the host."""


def find_blender_binary(configured: str | None = None) -> Path | None:
    """Resolve the headless Blender binary path, dereferencing symlinks for macOS .app bundle safety.

    On macOS, running Blender through a symlink such as ``~/.local/bin/blender`` can break its
    relative ``Resources/<ver>/scripts/modules`` lookup; resolving to the real binary fixes it.
    """
    candidates: list[Path] = []
    env_bin = configured if configured is not None else os.environ.get("VS_BLENDER_BIN", "")
    if env_bin and env_bin.strip():
        candidates.append(Path(env_bin.strip()).expanduser())
    candidates.append(DEFAULT_MACOS_BLENDER)
    candidates.append(DEFAULT_LOCAL_BIN_BLENDER)
    which_hit = shutil.which("blender")
    if which_hit:
        candidates.append(Path(which_hit))

    seen: set[str] = set()
    for raw in candidates:
        try:
            resolved = raw.resolve()
        except OSError:
            continue
        key = str(resolved)
        if key in seen:
            continue
        seen.add(key)
        if resolved.is_file() and os.access(resolved, os.X_OK):
            return resolved
    return None


def probe_blender_version(binary: Path, *, timeout_s: float = 15.0) -> str | None:
    """Read `blender --version` first line via `proc.run_bounded`."""
    try:
        res = proc.run_bounded(
            [str(binary), "--version"],
            timeout=media_timeout(timeout_s),
            cpu_limit=True,
            text=True,
            on_overflow="truncate",
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    first = (res.stdout or "").strip().splitlines()
    return first[0].strip() if first else None


def blender_status(settings: Settings | None = None) -> dict[str, Any]:
    """Report headless Blender availability, version, and compute backend settings."""
    cfg = settings or get_settings()
    binary = find_blender_binary(cfg.blender_bin or None)
    version = probe_blender_version(binary) if binary is not None else None
    return {
        "available": binary is not None,
        "binary": str(binary) if binary is not None else None,
        "version": version,
        "license": BLENDER_LICENSE,
        "remote_mode": cfg.blender_remote,
        "colab_enabled": bool(cfg.colab_enabled),
        "supported_aspects": ["9:16", "16:9", "1:1"],
        "supported_qualities": ["proxy", "final"],
        "supported_engines": ["auto", "eevee", "cycles", "workbench"],
        "allowed_asset_licenses": ["CC0-1.0", "CC-BY-4.0"],
        "breakdown_passes": list(BREAKDOWN_PASSES),
    }


def _sanitized_blender_env(work_dir: Path) -> dict[str, str]:
    """Minimal allow-listed environment so headless Blender never sees provider/API secrets."""
    home_dir = work_dir / ".blender_home"
    home_dir.mkdir(parents=True, exist_ok=True)
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(home_dir),
        "TMPDIR": str(home_dir),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "BLENDER_USER_CONFIG": str(home_dir / "config"),
        "BLENDER_USER_SCRIPTS": str(home_dir / "scripts"),
    }
    for key in ("DISPLAY", "XDG_RUNTIME_DIR", "__CF_USER_TEXT_ENCODING"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def run_blender_script(
    script_path: Path,
    config_path: Path,
    *,
    work_dir: Path,
    render_layer: Literal["final", "solid", "wireframe", "lighting"] = "final",
    reopen_blend: Path | None = None,
    settings: Settings | None = None,
    base_timeout_s: float = 180.0,
) -> dict[str, Any]:
    """Execute our generated script in a fresh isolated headless Blender process."""
    cfg = settings or get_settings()
    binary = find_blender_binary(cfg.blender_bin or None)
    if binary is None:
        raise BlenderUnavailableError(
            "Blender binary not found; install Blender or set VS_BLENDER_BIN=/path/to/Blender"
        )

    cmd = [
        str(binary),
        "-b",
        "--factory-startup",
        "--python-exit-code",
        "1",
        "--python",
        str(script_path.resolve()),
        "--",
        "--config",
        str(config_path.resolve()),
        "--pass",
        render_layer,
    ]
    if reopen_blend is not None:
        cmd.extend(["--reopen-check", str(reopen_blend.resolve())])

    try:
        res = proc.run_bounded(
            cmd,
            timeout=media_timeout(base_timeout_s),
            cpu_limit=True,
            env=_sanitized_blender_env(work_dir),
            cwd=work_dir,
            text=True,
            on_overflow="truncate",
        )
    except subprocess.TimeoutExpired as exc:
        raise BlenderRenderError(f"headless Blender timed out after {exc.timeout:.0f}s (pass={render_layer})") from exc
    except OSError as exc:
        raise BlenderRenderError(f"failed to launch headless Blender: {exc}") from exc

    if res.returncode != 0:
        tail = ((res.stderr or "") + "\n" + (res.stdout or "")).strip()[-1200:]
        raise BlenderRenderError(f"headless Blender exited {res.returncode} (pass={render_layer}): {tail}")

    parsed: dict[str, Any] = {}
    for line in (res.stdout or "").splitlines():
        if line.startswith("BLENDER_RENDER_SUMMARY:"):
            try:
                parsed = json.loads(line.split("BLENDER_RENDER_SUMMARY:", 1)[1])
            except ValueError:
                pass
        elif reopen_blend is not None and line.strip().startswith('{"reopen_ok"'):
            try:
                parsed = json.loads(line.strip())
            except ValueError:
                pass
    return parsed


def _parse_rate(raw: str | None) -> float:
    if not raw or raw == "0/0":
        return 0.0
    if "/" in raw:
        num_s, den_s = raw.split("/", 1)
        try:
            den = float(den_s)
            return float(num_s) / den if den else 0.0
        except ValueError:
            return 0.0
    try:
        return float(raw)
    except ValueError:
        return 0.0


def _orientation_for(width: int, height: int) -> Literal["portrait", "landscape", "square"]:
    if height > width:
        return "portrait"
    if width > height:
        return "landscape"
    return "square"


def _expected_orientation(aspect: AspectRatio) -> Literal["portrait", "landscape", "square"]:
    if aspect == "9:16":
        return "portrait"
    if aspect == "16:9":
        return "landscape"
    return "square"


def encode_frames_to_mp4(
    frames_dir: Path,
    frame_numbers: list[int],
    output_mp4: Path,
    *,
    fps: int,
    width: int,
    height: int,
    include_silent_audio: bool = True,
    base_timeout_s: float = 90.0,
) -> Path:
    """Encode export frames ``F .. F + N - 1`` into a TV-range BT.709 H.264 MP4."""
    if not frame_numbers:
        raise BlenderRenderError("no export frames to encode")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise BlenderRenderError("ffmpeg is required to encode Blender renders")

    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vs-blender-seq-", dir=output_mp4.parent) as tmp_raw:
        seq_dir = Path(tmp_raw)
        for idx, frame_num in enumerate(frame_numbers):
            src = frames_dir / frame_filename(frame_num)
            if not src.is_file() or src.stat().st_size == 0:
                raise BlenderRenderError(f"missing rendered frame {src.name} for export")
            dst = seq_dir / f"seq_{idx:05d}.png"
            try:
                os.link(src, dst)
            except OSError:
                shutil.copy2(src, dst)

        duration_s = len(frame_numbers) / float(fps)
        cmd = [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-framerate",
            str(fps),
            "-i",
            str(seq_dir / "seq_%05d.png"),
        ]
        if include_silent_audio:
            cmd.extend(
                [
                    "-f",
                    "lavfi",
                    "-t",
                    f"{duration_s:.6f}",
                    "-i",
                    "anullsrc=channel_layout=stereo:sample_rate=48000",
                ]
            )
        cmd.extend(
            [
                "-vf",
                f"scale={width}:{height}:flags=lanczos,format=yuv420p",
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
                "-r",
                str(fps),
                "-color_range",
                "tv",
                "-colorspace",
                "bt709",
                "-color_primaries",
                "bt709",
                "-color_trc",
                "bt709",
                "-movflags",
                "+faststart",
            ]
        )
        if include_silent_audio:
            cmd.extend(["-c:a", "aac", "-b:a", "128k", "-shortest"])
        else:
            cmd.append("-an")
        cmd.append(str(output_mp4))

        res = proc.run_bounded(
            cmd,
            timeout=media_timeout(base_timeout_s),
            cpu_limit=True,
            text=True,
            on_overflow="truncate",
        )
        if res.returncode != 0:
            raise BlenderRenderError(f"ffmpeg encode failed ({res.returncode}): {(res.stderr or '')[-800:]}")
    return output_mp4


@dataclass
class MovieCheckResult:
    """Measured delivery QA report from decoding the actual exported MP4 (separated from human playback)."""

    path: str
    passed: bool
    width: int
    height: int
    fps: float
    frame_count: int
    duration_s: float
    orientation: str
    pix_fmt: str
    color_range: str
    color_space: str
    has_audio: bool
    first_vs_last_mae: float | None
    first_vs_last_max_diff: float | None
    defects: list[str] = field(default_factory=list)
    not_verified: list[str] = field(
        default_factory=lambda: [
            "human_aesthetic_playback_review",
            "perceptual_motion_blur_feel",
            "phone_screen_silhouette_taste_check",
        ]
    )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def check_movie(
    mp4_path: Path,
    *,
    expected_width: int,
    expected_height: int,
    expected_fps: int,
    expected_frames: int,
    expected_aspect: AspectRatio,
    loop: bool = True,
    first_vs_last_threshold: float = 0.25,
) -> MovieCheckResult:
    """Decode and inspect an exported MP4 with ffprobe + first-vs-last frame comparison."""
    ffprobe = shutil.which("ffprobe")
    ffmpeg = shutil.which("ffmpeg")
    if not ffprobe or not ffmpeg:
        raise BlenderRenderError("ffprobe and ffmpeg are required for delivery QA checks")

    probe_cmd = [
        ffprobe,
        "-v",
        "error",
        "-count_frames",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(mp4_path),
    ]
    res = proc.run_bounded(probe_cmd, timeout=media_timeout(30.0), cpu_limit=True, text=True)
    if res.returncode != 0:
        raise BlenderRenderError(f"ffprobe failed on {mp4_path.name}: {(res.stderr or '')[-600:]}")

    data = json.loads(res.stdout or "{}")
    streams = data.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if vstream is None:
        raise BlenderRenderError(f"no video stream found in {mp4_path.name}")

    width = int(vstream.get("width") or 0)
    height = int(vstream.get("height") or 0)
    fps = round(_parse_rate(vstream.get("r_frame_rate") or vstream.get("avg_frame_rate")), 3)
    raw_frames = vstream.get("nb_read_frames") or vstream.get("nb_frames") or "0"
    frame_count = int(raw_frames)
    duration_s = round(float(vstream.get("duration") or (data.get("format") or {}).get("duration") or 0.0), 4)
    orientation = _orientation_for(width, height)
    pix_fmt = str(vstream.get("pix_fmt") or "")
    color_range = str(vstream.get("color_range") or "")
    color_space = str(vstream.get("color_space") or "")
    has_audio = astream is not None

    defects: list[str] = []
    if (width, height) != (expected_width, expected_height):
        defects.append(f"size_mismatch: got {width}x{height}, expected {expected_width}x{expected_height}")
    if abs(fps - expected_fps) > 0.15:
        defects.append(f"fps_mismatch: got {fps}, expected {expected_fps}")
    if frame_count != expected_frames:
        defects.append(f"frame_count_mismatch: got {frame_count}, expected {expected_frames}")
    want_orient = _expected_orientation(expected_aspect)
    if orientation != want_orient and expected_width != expected_height:
        defects.append(f"orientation_mismatch: got {orientation}, expected {want_orient}")
    if pix_fmt != "yuv420p":
        defects.append(f"pix_fmt_mismatch: got {pix_fmt!r}, expected 'yuv420p'")
    if color_range and color_range != "tv":
        defects.append(f"color_range_mismatch: got {color_range!r}, expected 'tv'")
    if color_space and color_space != "bt709":
        defects.append(f"color_space_mismatch: got {color_space!r}, expected 'bt709'")

    first_vs_last_mae: float | None = None
    first_vs_last_max_diff: float | None = None
    if frame_count >= 2:
        with tempfile.TemporaryDirectory(prefix="vs-blender-qa-") as tmp_raw:
            tmp = Path(tmp_raw)
            first_png = tmp / "first.png"
            last_png = tmp / "last.png"
            last_idx = max(0, frame_count - 1)
            for idx, target_png in ((0, first_png), (last_idx, last_png)):
                ecmd = [
                    ffmpeg,
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(mp4_path),
                    "-vf",
                    f"select=eq(n\\,{idx})",
                    "-vframes",
                    "1",
                    str(target_png),
                ]
                eres = proc.run_bounded(ecmd, timeout=media_timeout(20.0), cpu_limit=True, text=True)
                if eres.returncode != 0 or not target_png.is_file():
                    defects.append(f"decode_frame_{idx}_failed")
            if first_png.is_file() and last_png.is_file():
                diff = compare_images_rgb(first_png, last_png)
                first_vs_last_mae = diff.mae
                first_vs_last_max_diff = diff.max_channel_diff
                if loop and first_vs_last_mae > first_vs_last_threshold:
                    defects.append(
                        f"first_vs_last_jump: decoded frame 0 vs {last_idx} MAE={first_vs_last_mae:.5f} "
                        f"> {first_vs_last_threshold:.5f}"
                    )

    return MovieCheckResult(
        path=str(mp4_path),
        passed=not defects,
        width=width,
        height=height,
        fps=fps,
        frame_count=frame_count,
        duration_s=duration_s,
        orientation=orientation,
        pix_fmt=pix_fmt,
        color_range=color_range,
        color_space=color_space,
        has_audio=has_audio,
        first_vs_last_mae=first_vs_last_mae,
        first_vs_last_max_diff=first_vs_last_max_diff,
        defects=defects,
    )


def build_breakdown_reel(
    pass_dirs: dict[str, Path],
    frame_numbers: list[int],
    output_mp4: Path,
    *,
    fps: int,
    width: int,
    height: int,
) -> Path:
    """Build a synchronized wipe reel across solid -> wireframe -> lighting -> final for the exact same frames."""
    missing = [p for p in BREAKDOWN_PASSES if p not in pass_dirs]
    if missing:
        raise BlenderRenderError(f"missing breakdown pass directories: {', '.join(missing)}")
    if not frame_numbers:
        raise BlenderRenderError("no frames available for breakdown reel")

    total = len(frame_numbers)
    wipe_dir = output_mp4.parent / "frames" / "breakdown_wipe"
    wipe_dir.mkdir(parents=True, exist_ok=True)
    # 3 synchronized wipe transitions across the 4 passes: solid -> wireframe -> lighting -> final
    num_transitions = len(BREAKDOWN_PASSES) - 1

    for idx, frame_num in enumerate(frame_numbers):
        fname = frame_filename(frame_num)
        progress = idx / float(max(1, total - 1)) if total > 1 else 1.0
        scaled = progress * num_transitions
        seg_idx = min(num_transitions - 1, int(scaled))
        local_t = max(0.0, min(1.0, scaled - seg_idx))
        left_pass = BREAKDOWN_PASSES[seg_idx + 1]
        right_pass = BREAKDOWN_PASSES[seg_idx]

        with (
            Image.open(pass_dirs[left_pass] / fname) as img_left_raw,
            Image.open(pass_dirs[right_pass] / fname) as img_right_raw,
        ):
            img_left = img_left_raw.convert("RGB").resize((width, height))
            img_right = img_right_raw.convert("RGB").resize((width, height))
            split_x = int(round(local_t * width))
            composite = img_right.copy()
            if split_x > 0:
                crop = img_left.crop((0, 0, split_x, height))
                composite.paste(crop, (0, 0))
            draw = ImageDraw.Draw(composite)
            if 0 < split_x < width:
                line_w = max(2, width // 160)
                draw.rectangle((split_x - line_w // 2, 0, split_x + line_w // 2, height), fill=(248, 250, 252))
            # Subtle pass label bar in top-left corner when frame is large enough to be legible.
            if width >= 120 and height >= 120:
                active_label = BREAKDOWN_LABELS[left_pass] if local_t >= 0.5 else BREAKDOWN_LABELS[right_pass]
                bar_h = max(18, height // 24)
                bar_w = min(width - 12, max(110, len(active_label) * 7 + 16))
                draw.rectangle((6, 6, 6 + bar_w, 6 + bar_h), fill=(11, 14, 20))
                draw.text((12, 9), active_label, fill=(248, 250, 252))
            composite.save(wipe_dir / fname, format="PNG")

    return encode_frames_to_mp4(
        wipe_dir,
        frame_numbers,
        output_mp4,
        fps=fps,
        width=width,
        height=height,
        include_silent_audio=True,
    )


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class BlenderShotResult:
    """Complete artifacts and measured QA telemetry from a Blender 3D loop render."""

    out_dir: Path
    output_mp4: Path
    blend_path: Path
    render_settings_path: Path
    credits_path: Path
    verify_path: Path
    manifest_path: Path
    seam_start_png: Path | None
    seam_end_png: Path | None
    breakdown_mp4: Path | None
    plan: LoopFramePlan
    seam_check: SeamCheckResult | None
    movie_check: MovieCheckResult
    breakdown_movie_check: MovieCheckResult | None
    reopen_verified: bool
    blender_summary: dict[str, Any]
    remote_mode: ComputeTarget = "local"

    def to_dict(self) -> dict[str, Any]:
        files: dict[str, dict[str, Any]] = {}
        for key, p in (
            ("output.mp4", self.output_mp4),
            ("breakdown.mp4", self.breakdown_mp4),
            ("scene.blend", self.blend_path),
            ("render_settings.json", self.render_settings_path),
            ("credits.json", self.credits_path),
            ("verify.json", self.verify_path),
            ("seam_start.png", self.seam_start_png),
            ("seam_end.png", self.seam_end_png),
            ("manifest.json", self.manifest_path),
        ):
            if p is not None and p.is_file():
                files[key] = {"size_bytes": p.stat().st_size, "sha256": _file_sha256(p)}
        return {
            "remote_mode": self.remote_mode,
            "plan": self.plan.to_dict(),
            "blender": self.blender_summary,
            "reopen_verified": self.reopen_verified,
            "seam_check": self.seam_check.to_dict() if self.seam_check else None,
            "movie_check": self.movie_check.to_dict(),
            "breakdown_movie_check": self.breakdown_movie_check.to_dict() if self.breakdown_movie_check else None,
            "files": files,
        }


def render_blender_shot(
    spec: ShotSpec,
    out_dir: Path,
    *,
    settings: Settings | None = None,
    on_stage: Callable[[str], None] | None = None,
    verify_reopen: bool = True,
) -> BlenderShotResult:
    """Run the complete clean-room Blender 3D loop pipeline in ``out_dir``."""
    cfg = settings or get_settings()
    out_dir.mkdir(parents=True, exist_ok=True)
    notify = on_stage or (lambda _stage: None)

    notify("prepare")
    plan = build_loop_frame_plan(
        duration_s=spec.duration_s,
        fps=spec.fps,
        start_frame=spec.start_frame,
        loop=spec.loop,
        shutter_handles=spec.shutter_handles,
    )
    script_path, config_path, plan = write_scene_bundle(spec, out_dir, plan=plan)
    width, height = spec.target_resolution()

    notify("render_final")
    base_timeout = 300.0 if spec.quality == "final" else 180.0
    blender_summary = run_blender_script(
        script_path,
        config_path,
        work_dir=out_dir,
        render_layer="final",
        settings=cfg,
        base_timeout_s=base_timeout,
    )

    blend_path = out_dir / "scene.blend"
    reopen_verified = False
    if verify_reopen and blend_path.is_file():
        notify("verify_blend")
        reopen = run_blender_script(
            script_path,
            config_path,
            work_dir=out_dir,
            reopen_blend=blend_path,
            settings=cfg,
            base_timeout_s=30.0,
        )
        reopen_verified = bool(reopen.get("reopen_ok"))

    final_frames_dir = out_dir / "frames" / "final"
    seam_start_src = final_frames_dir / frame_filename(plan.seam_start_frame)
    seam_end_src = final_frames_dir / frame_filename(plan.seam_end_frame)
    seam_start_png: Path | None = None
    seam_end_png: Path | None = None
    if seam_start_src.is_file():
        seam_start_png = out_dir / "seam_start.png"
        shutil.copy2(seam_start_src, seam_start_png)
    if seam_end_src.is_file():
        seam_end_png = out_dir / "seam_end.png"
        shutil.copy2(seam_end_src, seam_end_png)

    seam_check: SeamCheckResult | None = None
    if spec.loop:
        notify("seam_check")
        seam_state_path = out_dir / "seam_state.json"
        seam_states: dict[str, Any] = {}
        if seam_state_path.is_file():
            try:
                seam_states = json.loads(seam_state_path.read_text(encoding="utf-8"))
            except ValueError:
                seam_states = {}
        seam_check = evaluate_seam(
            frame_a=plan.seam_start_frame,
            frame_b=plan.seam_end_frame,
            image_a=seam_start_png,
            image_b=seam_end_png,
            state_a=seam_states.get(str(plan.seam_start_frame)),
            state_b=seam_states.get(str(plan.seam_end_frame)),
            pixel_threshold=spec.seam_pixel_threshold,
            transform_threshold=spec.seam_transform_threshold,
        )

    notify("encode")
    output_mp4 = encode_frames_to_mp4(
        final_frames_dir,
        plan.export_frame_numbers,
        out_dir / "output.mp4",
        fps=plan.fps,
        width=width,
        height=height,
        include_silent_audio=True,
    )

    notify("movie_check")
    movie_check = check_movie(
        output_mp4,
        expected_width=width,
        expected_height=height,
        expected_fps=plan.fps,
        expected_frames=len(plan.export_frame_numbers),
        expected_aspect=spec.aspect,
        loop=spec.loop,
    )

    breakdown_mp4: Path | None = None
    breakdown_movie_check: MovieCheckResult | None = None
    if spec.breakdown:
        notify("render_breakdown")
        pass_dirs: dict[str, Path] = {"final": final_frames_dir}
        for layer_name in ("solid", "wireframe", "lighting"):
            run_blender_script(
                script_path,
                config_path,
                work_dir=out_dir,
                render_layer=layer_name,  # type: ignore[arg-type]
                settings=cfg,
                base_timeout_s=180.0,
            )
            pass_dirs[layer_name] = out_dir / "frames" / layer_name
        breakdown_mp4 = build_breakdown_reel(
            pass_dirs,
            plan.export_frame_numbers,
            out_dir / "breakdown.mp4",
            fps=plan.fps,
            width=width,
            height=height,
        )
        breakdown_movie_check = check_movie(
            breakdown_mp4,
            expected_width=width,
            expected_height=height,
            expected_fps=plan.fps,
            expected_frames=len(plan.export_frame_numbers),
            expected_aspect=spec.aspect,
            loop=False,
        )

    verify_path = out_dir / "verify.json"
    verify_payload = {
        "ok": movie_check.passed
        and (seam_check.passed if seam_check is not None else True)
        and (breakdown_movie_check.passed if breakdown_movie_check is not None else True),
        "reopen_verified": reopen_verified,
        "plan": plan.to_dict(),
        "seam_check": seam_check.to_dict() if seam_check is not None else None,
        "movie_check": movie_check.to_dict(),
        "breakdown_movie_check": breakdown_movie_check.to_dict() if breakdown_movie_check is not None else None,
    }
    verify_path.write_text(json.dumps(verify_payload, indent=2), encoding="utf-8")

    manifest_path = out_dir / "manifest.json"
    result = BlenderShotResult(
        out_dir=out_dir,
        output_mp4=output_mp4,
        blend_path=blend_path,
        render_settings_path=out_dir / "render_settings.json",
        credits_path=out_dir / "credits.json",
        verify_path=verify_path,
        manifest_path=manifest_path,
        seam_start_png=seam_start_png,
        seam_end_png=seam_end_png,
        breakdown_mp4=breakdown_mp4,
        plan=plan,
        seam_check=seam_check,
        movie_check=movie_check,
        breakdown_movie_check=breakdown_movie_check,
        reopen_verified=reopen_verified,
        blender_summary=blender_summary,
        remote_mode="local",
    )
    manifest_path.write_text(json.dumps(result.to_dict(), indent=2), encoding="utf-8")
    return result
