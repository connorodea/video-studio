"""Seamless 3D loop timing math, quaternion continuity, and seam-check evaluators.

Implements the exact loop invariants from our clean-room method notes:
- Cycle length: ``N = max(2, round(duration_s * fps))``
- Continuous phase: ``t = (frame - F) / N`` (so ``t(F) = 0.0`` and ``t(F + N) = 1.0``)
- Render range: ``F .. F + N`` plus ``shutter_handles`` on both sides (for motion-blur subframes)
- Export range: ``F .. F + N - 1`` (exactly ``N`` frames so the loop never double-holds the seam frame)
- Seam check: compare frame ``F + N`` against frame ``F`` on both rendered pixels and per-object/camera transforms
  (with quaternion sign continuity), raising defects when either metric exceeds its threshold.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops


@dataclass(frozen=True)
class LoopFramePlan:
    """Deterministic frame schedule for a Blender 3D shot."""

    start_frame: int
    cycle_frames: int
    fps: int
    duration_s: float
    loop: bool
    shutter_handles: int

    @property
    def seam_start_frame(self) -> int:
        """Frame ``F`` (phase t = 0.0)."""
        return self.start_frame

    @property
    def seam_end_frame(self) -> int:
        """Frame ``F + N`` (phase t = 1.0) — compared against ``F`` for seamlessness."""
        return self.start_frame + self.cycle_frames

    @property
    def render_start_frame(self) -> int:
        """First frame to render, including leading shutter handle."""
        return self.start_frame - self.shutter_handles

    @property
    def render_end_frame(self) -> int:
        """Last frame to render: ``F + N + handles`` for loops, ``F + N - 1 + handles`` for non-loops."""
        base_end = self.seam_end_frame if self.loop else (self.start_frame + self.cycle_frames - 1)
        return base_end + self.shutter_handles

    @property
    def export_start_frame(self) -> int:
        """First exported frame ``F``."""
        return self.start_frame

    @property
    def export_end_frame(self) -> int:
        """Last exported frame ``F + N - 1`` (exact ``N`` frames exported)."""
        return self.start_frame + self.cycle_frames - 1

    @property
    def export_frame_numbers(self) -> list[int]:
        return list(range(self.export_start_frame, self.export_end_frame + 1))

    @property
    def render_frame_numbers(self) -> list[int]:
        return list(range(self.render_start_frame, self.render_end_frame + 1))

    def phase(self, frame: int) -> float:
        """Continuous loop phase ``t = (frame - F) / N``."""
        return (frame - self.start_frame) / float(self.cycle_frames)

    def wrapped_phase(self, frame: int) -> float:
        """Periodic phase wrapped to ``[0.0, 1.0)``."""
        return wrap_phase(self.phase(frame))

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_frame": self.start_frame,
            "cycle_frames": self.cycle_frames,
            "fps": self.fps,
            "duration_s": self.duration_s,
            "loop": self.loop,
            "shutter_handles": self.shutter_handles,
            "render_start_frame": self.render_start_frame,
            "render_end_frame": self.render_end_frame,
            "render_frame_count": len(self.render_frame_numbers),
            "export_start_frame": self.export_start_frame,
            "export_end_frame": self.export_end_frame,
            "export_frame_count": len(self.export_frame_numbers),
            "seam_start_frame": self.seam_start_frame,
            "seam_end_frame": self.seam_end_frame,
        }


def build_loop_frame_plan(
    *,
    duration_s: float,
    fps: int,
    start_frame: int = 1,
    loop: bool = True,
    shutter_handles: int = 1,
) -> LoopFramePlan:
    """Compute the exact render, export, and seam-check frame schedule for a shot."""
    if duration_s <= 0:
        raise ValueError("duration_s must be positive")
    if fps < 1:
        raise ValueError("fps must be >= 1")
    if shutter_handles < 0:
        raise ValueError("shutter_handles must be >= 0")
    cycle_frames = max(2, int(round(duration_s * fps)))
    return LoopFramePlan(
        start_frame=int(start_frame),
        cycle_frames=cycle_frames,
        fps=int(fps),
        duration_s=cycle_frames / float(fps),
        loop=bool(loop),
        shutter_handles=int(shutter_handles),
    )


def wrap_phase(t: float) -> float:
    """Wrap continuous phase ``t`` into ``[0.0, 1.0)``."""
    return t - math.floor(t)


def periodic_angle(t: float, cycles: int = 1, phase_offset: float = 0.0) -> float:
    """Continuous angle in radians completing an exact integer number of turns per cycle."""
    return 2.0 * math.pi * int(cycles) * t + phase_offset


def tile_offset(t: float, tile_length: float, tiles_per_cycle: int = 1) -> float:
    """Exact tiled travel offset so repeating surroundings wrap seamlessly across a loop."""
    if tile_length <= 0:
        raise ValueError("tile_length must be positive")
    return ((t * int(tiles_per_cycle)) % 1.0) * tile_length


def quaternion_sign_continuous(
    q_current: tuple[float, float, float, float],
    q_previous: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    """Ensure quaternion sign continuity (flip ``-q`` when dot product with previous is negative)."""
    dot = sum(a * b for a, b in zip(q_current, q_previous, strict=True))
    if dot < 0.0:
        return (-q_current[0], -q_current[1], -q_current[2], -q_current[3])
    return q_current


def quaternion_distance(
    q_a: tuple[float, float, float, float],
    q_b: tuple[float, float, float, float],
) -> float:
    """Euclidean distance between two orientation quaternions accounting for double-cover sign ``q == -q``."""
    d_pos = math.sqrt(sum((a - b) ** 2 for a, b in zip(q_a, q_b, strict=True)))
    d_neg = math.sqrt(sum((a + b) ** 2 for a, b in zip(q_a, q_b, strict=True)))
    return min(d_pos, d_neg)


@dataclass
class PixelDiffMetrics:
    """Normalized RGB pixel comparison between two frames (range 0.0 .. 1.0)."""

    mae: float
    max_channel_diff: float
    width: int
    height: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compare_images_rgb(path_a: Path, path_b: Path) -> PixelDiffMetrics:
    """Compute normalized RGB mean absolute error and max channel difference between two images."""
    with Image.open(path_a) as img_a, Image.open(path_b) as img_b:
        rgb_a = img_a.convert("RGB")
        rgb_b = img_b.convert("RGB")
        if rgb_a.size != rgb_b.size:
            raise ValueError(f"seam image size mismatch: {rgb_a.size} vs {rgb_b.size}")
        diff = ImageChops.difference(rgb_a, rgb_b)
        hist = diff.histogram()  # 3 channels * 256 bins
        total_channels = rgb_a.width * rgb_a.height * 3
        if total_channels == 0:
            return PixelDiffMetrics(mae=0.0, max_channel_diff=0.0, width=rgb_a.width, height=rgb_a.height)
        weighted_sum = 0
        max_bin = 0
        for channel in range(3):
            offset = channel * 256
            for level in range(256):
                count = hist[offset + level]
                if count:
                    weighted_sum += level * count
                    if level > max_bin:
                        max_bin = level
        return PixelDiffMetrics(
            mae=round(weighted_sum / (total_channels * 255.0), 6),
            max_channel_diff=round(max_bin / 255.0, 6),
            width=rgb_a.width,
            height=rgb_a.height,
        )


def _vec_diff(v_a: list[float] | tuple[float, ...], v_b: list[float] | tuple[float, ...]) -> float:
    if len(v_a) != len(v_b):
        return float("inf")
    return math.sqrt(sum((float(a) - float(b)) ** 2 for a, b in zip(v_a, v_b, strict=True)))


def compare_seam_transforms(
    state_a: dict[str, Any],
    state_b: dict[str, Any],
) -> tuple[float, dict[str, dict[str, float]]]:
    """Compare per-object transforms and camera rig parameters between frame ``F`` and ``F + N``.

    Returns ``(max_diff, per_object_diffs)``.
    """
    per_object: dict[str, dict[str, float]] = {}
    max_diff = 0.0

    objs_a: dict[str, Any] = state_a.get("objects") or {}
    objs_b: dict[str, Any] = state_b.get("objects") or {}
    all_names = sorted(set(objs_a) | set(objs_b))
    for name in all_names:
        if name not in objs_a or name not in objs_b:
            per_object[name] = {"missing": 1.0}
            max_diff = max(max_diff, 1.0)
            continue
        oa = objs_a[name]
        ob = objs_b[name]
        diffs: dict[str, float] = {}
        if "location" in oa and "location" in ob:
            diffs["location"] = round(_vec_diff(oa["location"], ob["location"]), 8)
        if "rotation_quaternion" in oa and "rotation_quaternion" in ob:
            qa = tuple(float(x) for x in oa["rotation_quaternion"])
            qb = tuple(float(x) for x in ob["rotation_quaternion"])
            if len(qa) == 4 and len(qb) == 4:
                diffs["rotation_quaternion"] = round(quaternion_distance(qa, qb), 8)
        if "scale" in oa and "scale" in ob:
            diffs["scale"] = round(_vec_diff(oa["scale"], ob["scale"]), 8)
        if diffs:
            per_object[name] = diffs
            max_diff = max(max_diff, max(diffs.values()))

    cam_a: dict[str, Any] = state_a.get("camera") or {}
    cam_b: dict[str, Any] = state_b.get("camera") or {}
    if cam_a or cam_b:
        cam_diffs: dict[str, float] = {}
        for vec_key in ("position", "target", "focus"):
            if vec_key in cam_a and vec_key in cam_b:
                cam_diffs[vec_key] = round(_vec_diff(cam_a[vec_key], cam_b[vec_key]), 8)
        for scalar_key in ("lens_mm", "roll_rad", "focus_distance"):
            if scalar_key in cam_a and scalar_key in cam_b:
                cam_diffs[scalar_key] = round(abs(float(cam_a[scalar_key]) - float(cam_b[scalar_key])), 8)
        if cam_diffs:
            per_object["__camera__"] = cam_diffs
            max_diff = max(max_diff, max(cam_diffs.values()))

    return round(max_diff, 8), per_object


@dataclass
class SeamCheckResult:
    """Measured seam continuity verdict comparing frame ``F + N`` against frame ``F``."""

    frame_a: int
    frame_b: int
    pixel_mae: float | None
    pixel_max_diff: float | None
    pixel_threshold: float
    max_transform_diff: float | None
    transform_threshold: float
    object_diffs: dict[str, dict[str, float]] = field(default_factory=dict)
    passed: bool = True
    defects: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_seam(
    *,
    frame_a: int,
    frame_b: int,
    image_a: Path | None,
    image_b: Path | None,
    state_a: dict[str, Any] | None,
    state_b: dict[str, Any] | None,
    pixel_threshold: float = 0.04,
    transform_threshold: float = 1e-4,
) -> SeamCheckResult:
    """Run pixel diff and per-object transform diff checks on the loop seam ``(F, F + N)``."""
    defects: list[str] = []
    pixel_mae: float | None = None
    pixel_max_diff: float | None = None
    max_transform_diff: float | None = None
    object_diffs: dict[str, dict[str, float]] = {}

    if image_a is not None and image_b is not None:
        if not image_a.is_file() or not image_b.is_file():
            defects.append(f"seam_frame_missing: expected both {image_a.name} and {image_b.name}")
        else:
            metrics = compare_images_rgb(image_a, image_b)
            pixel_mae = metrics.mae
            pixel_max_diff = metrics.max_channel_diff
            if pixel_mae > pixel_threshold:
                defects.append(
                    f"seam_pixel_diff_exceeded: frame {frame_b} vs {frame_a} "
                    f"MAE={pixel_mae:.5f} > {pixel_threshold:.5f}"
                )

    if state_a is not None and state_b is not None:
        max_transform_diff, object_diffs = compare_seam_transforms(state_a, state_b)
        if max_transform_diff > transform_threshold:
            worst = sorted(
                ((name, max(d.values())) for name, d in object_diffs.items() if d),
                key=lambda item: item[1],
                reverse=True,
            )
            detail = ", ".join(f"{name}={val:.6f}" for name, val in worst[:4])
            defects.append(
                f"seam_transform_diff_exceeded: frame {frame_b} vs {frame_a} max_diff={max_transform_diff:.6f} "
                f"> {transform_threshold:.6f} ({detail})"
            )

    return SeamCheckResult(
        frame_a=frame_a,
        frame_b=frame_b,
        pixel_mae=pixel_mae,
        pixel_max_diff=pixel_max_diff,
        pixel_threshold=pixel_threshold,
        max_transform_diff=max_transform_diff,
        transform_threshold=transform_threshold,
        object_diffs=object_diffs,
        passed=not defects,
        defects=defects,
    )
