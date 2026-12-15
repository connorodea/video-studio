"""Pydantic v2 ShotSpec and asset-licensing contracts for headless Blender 3D loops.

Clean-room implementation written from first principles based on general 3D loop production
techniques documented in `docs/BLENDER_3D.md`. No code, scripts, or prompts are copied from
any unlicensed upstream repository.
"""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

AspectRatio = Literal["9:16", "16:9", "1:1"]
ShotQuality = Literal["proxy", "final"]
RenderEngineChoice = Literal["auto", "eevee", "cycles", "workbench"]
SubjectKind = Literal[
    "kinetic_sculpture",
    "monolith",
    "orbital_rings",
    "prism_array",
    "studio_product",
    "custom",
]
CameraMoveName = Literal[
    "orbit",
    "dolly",
    "reveal",
    "crane",
    "push_pull",
    "figure_eight",
    "static",
]
AssetRole = Literal["hdri", "texture", "mesh", "reference"]
ComputeTarget = Literal["local", "colab"]

# Allowed external asset licenses: CC0 (public domain dedication) and CC-BY-4.0 (attribution required).
# All other licenses (including all-rights-reserved, CC-BY-NC, GPL, proprietary, or blank) are refused.
ALLOWED_ASSET_LICENSES: dict[str, str] = {
    "cc0": "CC0-1.0",
    "cc0-1.0": "CC0-1.0",
    "cc0 1.0": "CC0-1.0",
    "cc-by-4.0": "CC-BY-4.0",
    "cc by 4.0": "CC-BY-4.0",
    "cc-by": "CC-BY-4.0",
}

ASPECT_PROXY_RES: dict[AspectRatio, tuple[int, int]] = {
    "9:16": (360, 640),
    "16:9": (640, 360),
    "1:1": (480, 480),
}

ASPECT_FINAL_RES: dict[AspectRatio, tuple[int, int]] = {
    "9:16": (1080, 1920),
    "16:9": (1920, 1080),
    "1:1": (1080, 1080),
}

MOOD_PALETTES: dict[str, dict[str, Any]] = {
    "cinematic": {
        "bg_rgb": (0.018, 0.024, 0.038),
        "floor_rgb": (0.032, 0.038, 0.052),
        "primary_rgb": (0.78, 0.56, 0.24),
        "accent_rgb": (0.18, 0.58, 0.88),
        "key_rgb": (1.0, 0.93, 0.84),
        "key_energy": 420.0,
        "rim_rgb": (0.55, 0.80, 1.0),
        "rim_energy": 280.0,
        "fill_rgb": (0.65, 0.72, 0.92),
        "fill_energy": 95.0,
    },
    "minimal": {
        "bg_rgb": (0.14, 0.15, 0.17),
        "floor_rgb": (0.20, 0.21, 0.23),
        "primary_rgb": (0.86, 0.86, 0.88),
        "accent_rgb": (0.16, 0.18, 0.22),
        "key_rgb": (1.0, 0.99, 0.97),
        "key_energy": 360.0,
        "rim_rgb": (0.95, 0.97, 1.0),
        "rim_energy": 180.0,
        "fill_rgb": (0.88, 0.90, 0.95),
        "fill_energy": 140.0,
    },
    "dramatic": {
        "bg_rgb": (0.008, 0.010, 0.015),
        "floor_rgb": (0.016, 0.018, 0.024),
        "primary_rgb": (0.84, 0.30, 0.14),
        "accent_rgb": (0.92, 0.72, 0.26),
        "key_rgb": (1.0, 0.84, 0.68),
        "key_energy": 560.0,
        "rim_rgb": (0.38, 0.64, 1.0),
        "rim_energy": 360.0,
        "fill_rgb": (0.28, 0.36, 0.52),
        "fill_energy": 45.0,
    },
    "warm": {
        "bg_rgb": (0.055, 0.032, 0.024),
        "floor_rgb": (0.085, 0.052, 0.040),
        "primary_rgb": (0.88, 0.54, 0.22),
        "accent_rgb": (0.96, 0.78, 0.42),
        "key_rgb": (1.0, 0.86, 0.68),
        "key_energy": 440.0,
        "rim_rgb": (1.0, 0.70, 0.42),
        "rim_energy": 240.0,
        "fill_rgb": (0.92, 0.76, 0.64),
        "fill_energy": 110.0,
    },
    "cool": {
        "bg_rgb": (0.014, 0.028, 0.048),
        "floor_rgb": (0.024, 0.044, 0.068),
        "primary_rgb": (0.28, 0.66, 0.92),
        "accent_rgb": (0.62, 0.88, 0.98),
        "key_rgb": (0.84, 0.94, 1.0),
        "key_energy": 420.0,
        "rim_rgb": (0.42, 0.86, 1.0),
        "rim_energy": 300.0,
        "fill_rgb": (0.58, 0.72, 0.96),
        "fill_energy": 100.0,
    },
    "neon": {
        "bg_rgb": (0.012, 0.008, 0.024),
        "floor_rgb": (0.020, 0.014, 0.036),
        "primary_rgb": (0.92, 0.16, 0.58),
        "accent_rgb": (0.10, 0.90, 0.86),
        "key_rgb": (0.96, 0.48, 0.92),
        "key_energy": 460.0,
        "rim_rgb": (0.16, 0.96, 0.90),
        "rim_energy": 380.0,
        "fill_rgb": (0.46, 0.28, 0.88),
        "fill_energy": 90.0,
    },
    "editorial": {
        "bg_rgb": (0.035, 0.042, 0.058),
        "floor_rgb": (0.055, 0.062, 0.080),
        "primary_rgb": (0.88, 0.68, 0.22),
        "accent_rgb": (0.26, 0.64, 0.88),
        "key_rgb": (1.0, 0.96, 0.90),
        "key_energy": 390.0,
        "rim_rgb": (0.72, 0.86, 1.0),
        "rim_energy": 220.0,
        "fill_rgb": (0.76, 0.80, 0.90),
        "fill_energy": 115.0,
    },
}

MAX_DURATION_S = 30.0
MAX_FPS = 60
MAX_TOTAL_FRAMES = 900
MAX_CUSTOM_CODE_BYTES = 64 * 1024
MAX_ASSETS_PER_SHOT = 32
DEFAULT_PROXY_SAMPLES = 8
DEFAULT_FINAL_SAMPLES = 64


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


def normalize_asset_license(raw: str) -> str:
    """Validate and normalize an asset SPDX license id; allow CC0 and CC-BY-4.0 only."""
    cleaned = (raw or "").strip().lower().replace("_", "-")
    canonical = ALLOWED_ASSET_LICENSES.get(cleaned)
    if canonical is None:
        raise ValueError(
            f"unsupported asset license {raw!r}: only CC0 ('cc0' / 'CC0-1.0') and "
            "CC-BY-4.0 ('cc-by-4.0' / 'CC-BY-4.0') assets are allowed"
        )
    return canonical


class AssetCredit(_StrictModel):
    """External 3D/HDRI/texture asset metadata with mandatory CC0 or CC-BY-4.0 license proof."""

    name: str = Field(min_length=1, max_length=160)
    license_id: str = Field(
        min_length=1,
        max_length=64,
        description="SPDX license identifier: only cc0 / CC0-1.0 or cc-by-4.0 / CC-BY-4.0 allowed.",
    )
    source_url: str = Field(min_length=8, max_length=1024, description="Public HTTPS provenance URL for the asset.")
    attribution: str = Field(
        default="",
        max_length=400,
        description="Author/credit string (mandatory for CC-BY-4.0; recommended for CC0).",
    )
    role: AssetRole = "reference"

    @field_validator("license_id")
    @classmethod
    def _validate_license(cls, value: str) -> str:
        return normalize_asset_license(value)

    @field_validator("source_url")
    @classmethod
    def _validate_source_url(cls, value: str) -> str:
        cleaned = value.strip()
        parts = urlsplit(cleaned)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("source_url must be a public https:// URL without embedded credentials")
        return cleaned

    @model_validator(mode="after")
    def _require_attribution_for_cc_by(self) -> AssetCredit:
        if self.license_id == "CC-BY-4.0" and not self.attribution.strip():
            raise ValueError("attribution is required for CC-BY-4.0 assets")
        return self


class CameraMoveSpec(_StrictModel):
    """Explicit camera rig instruction separating position, target, focus point, lens, and roll."""

    move: CameraMoveName = "orbit"
    distance: float = Field(default=6.2, ge=1.2, le=40.0)
    elevation: float = Field(default=1.6, ge=-10.0, le=20.0)
    lens_mm: float = Field(default=50.0, ge=14.0, le=200.0)
    roll_deg: float = Field(default=0.0, ge=-45.0, le=45.0)
    focus_distance: float | None = Field(default=None, ge=0.5, le=100.0)
    cycles: int = Field(
        default=1,
        ge=1,
        le=8,
        description="Integer number of harmonic camera cycles per loop so frame F and F+N match.",
    )


class ShotSpec(_StrictModel):
    """Declarative specification for a cinematic headless Blender 3D loop shot."""

    subject: str = Field(min_length=2, max_length=500, description="Primary visual subject in the 3D scene.")
    action: str = Field(min_length=2, max_length=500, description="Primary visual motion or event during the shot.")
    mood: str = Field(
        default="cinematic",
        min_length=2,
        max_length=120,
        description="Lighting and color mood (cinematic, minimal, dramatic, warm, cool, neon, editorial, or custom).",
    )
    subject_kind: SubjectKind = Field(
        default="kinetic_sculpture",
        description="Procedural hero archetype in the built-in clean-room studio template library.",
    )
    camera_moves: list[CameraMoveSpec] = Field(
        default_factory=lambda: [CameraMoveSpec(move="orbit")],
        min_length=1,
        max_length=4,
    )
    aspect: AspectRatio = "9:16"
    duration_s: float = Field(default=4.0, gt=0.0, le=MAX_DURATION_S)
    fps: int = Field(default=30, ge=1, le=MAX_FPS)
    loop: bool = True
    quality: ShotQuality = "proxy"
    engine: RenderEngineChoice = "auto"
    samples: int | None = Field(default=None, ge=1, le=512)
    resolution_override: tuple[int, int] | None = Field(
        default=None,
        description="Optional explicit (width, height) override (even integers, 16..3840).",
    )
    seed: int = Field(default=42, ge=0, le=2**31 - 1)
    start_frame: int = Field(default=1, ge=1, le=100_000)
    shutter_handles: int = Field(default=1, ge=0, le=8)
    breakdown: bool = Field(
        default=False,
        description="Also render solid, wireframe, lighting-only, and final passes into a synchronized wipe reel.",
    )
    seam_pixel_threshold: float = Field(default=0.04, gt=0.0, le=1.0)
    seam_transform_threshold: float = Field(default=1e-4, gt=0.0, le=1.0)
    custom_bpy_code: str | None = Field(
        default=None,
        max_length=MAX_CUSTOM_CODE_BYTES,
        description="Optional AST-validated bpy snippet authored by the Director to customize the hero object.",
    )
    assets: list[AssetCredit] = Field(default_factory=list, max_length=MAX_ASSETS_PER_SHOT)

    @field_validator("camera_moves", mode="before")
    @classmethod
    def _coerce_camera_moves(cls, value: Any) -> Any:
        if value is None:
            return [CameraMoveSpec(move="orbit")]
        if isinstance(value, str):
            return [{"move": value}]
        if isinstance(value, list):
            coerced: list[Any] = []
            for item in value:
                if isinstance(item, str):
                    coerced.append({"move": item})
                else:
                    coerced.append(item)
            return coerced
        return value

    @field_validator("resolution_override")
    @classmethod
    def _validate_resolution_override(cls, value: tuple[int, int] | None) -> tuple[int, int] | None:
        if value is None:
            return None
        w, h = value
        if not (16 <= w <= 3840 and 16 <= h <= 3840):
            raise ValueError("resolution_override width and height must be between 16 and 3840")
        if w % 2 != 0 or h % 2 != 0:
            raise ValueError("resolution_override width and height must be even integers")
        return (int(w), int(h))

    @model_validator(mode="after")
    def _validate_frame_budget_and_safety(self) -> ShotSpec:
        total_frames = max(2, round(self.duration_s * self.fps))
        if total_frames > MAX_TOTAL_FRAMES:
            raise ValueError(
                f"requested shot requires {total_frames} frames (duration_s={self.duration_s}, fps={self.fps}), "
                f"which exceeds the per-shot cap of {MAX_TOTAL_FRAMES} frames"
            )
        if self.custom_bpy_code is not None:
            from video_studio.blender3d.safety import validate_bpy_code

            validate_bpy_code(self.custom_bpy_code)
        return self

    def target_resolution(self) -> tuple[int, int]:
        if self.resolution_override is not None:
            return self.resolution_override
        if self.quality == "final":
            return ASPECT_FINAL_RES[self.aspect]
        return ASPECT_PROXY_RES[self.aspect]

    def resolved_engine_preference(self) -> Literal["eevee", "cycles", "workbench"]:
        if self.engine != "auto":
            return self.engine
        return "cycles" if self.quality == "final" else "eevee"

    def resolved_samples(self) -> int:
        if self.samples is not None:
            return self.samples
        return DEFAULT_FINAL_SAMPLES if self.quality == "final" else DEFAULT_PROXY_SAMPLES

    def resolved_palette(self) -> dict[str, Any]:
        key = self.mood.strip().lower()
        if key in MOOD_PALETTES:
            return dict(MOOD_PALETTES[key])
        for name, palette in MOOD_PALETTES.items():
            if name in key:
                return dict(palette)
        return dict(MOOD_PALETTES["cinematic"])

    def credits_manifest(self) -> dict[str, Any]:
        return {
            "clean_room_notice": (
                "Generated by Video Studio's clean-room Blender 3D loop pipeline. "
                "Blender is executed strictly as an external GPL-3.0 headless subprocess."
            ),
            "blender_license": "GPL-3.0-or-later (external headless binary; rendered outputs are user-owned)",
            "seed": self.seed,
            "assets": [a.model_dump(mode="json") for a in self.assets],
        }
