"""Unit, safety, loop-math, Director integration, and real headless Blender smoke tests."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from video_studio.agentic_director.engine import AgenticDirectorEngine, FakeDirectorBrain
from video_studio.agentic_director.models import BeatItem, DirectorRunSpec, StyleFrame
from video_studio.blender3d import (
    AssetCredit,
    CameraMoveSpec,
    ShotSpec,
    UnsafeBpyCodeError,
    build_loop_frame_plan,
    compare_images_rgb,
    compare_seam_transforms,
    evaluate_seam,
    find_blender_binary,
    generate_scene_script,
    periodic_angle,
    quaternion_distance,
    quaternion_sign_continuous,
    render_blender_shot,
    tile_offset,
    validate_bpy_code,
    wrap_phase,
)
from video_studio.storyboard import AssetRef

# ---------- 1. ShotSpec validation & asset license enforcement ----------


def test_shot_spec_defaults_and_camera_move_coercion() -> None:
    spec = ShotSpec(
        subject="Brushed brass kinetic torus",
        action="Smooth continuous harmonic rotation",
        camera_moves=["orbit", "dolly"],
    )
    assert spec.aspect == "9:16"
    assert spec.quality == "proxy"
    assert spec.target_resolution() == (360, 640)
    assert spec.resolved_engine_preference() == "eevee"
    assert len(spec.camera_moves) == 2
    assert isinstance(spec.camera_moves[0], CameraMoveSpec)
    assert spec.camera_moves[0].move == "orbit"
    assert spec.camera_moves[1].move == "dolly"


def test_shot_spec_final_resolutions_and_engines() -> None:
    for aspect, expected in (("9:16", (1080, 1920)), ("16:9", (1920, 1080)), ("1:1", (1080, 1080))):
        spec = ShotSpec(subject="Monolith", action="Slow tilt", aspect=aspect, quality="final")
        assert spec.target_resolution() == expected
        assert spec.resolved_engine_preference() == "cycles"


def test_shot_spec_accepts_cc0_and_cc_by_4_0_assets() -> None:
    spec = ShotSpec(
        subject="Studio glass prism",
        action="Orbital ring sweep",
        assets=[
            AssetCredit(
                name="Studio Small 09 HDRI",
                license_id="cc0",
                source_url="https://polyhaven.com/a/studio_small_09",
                attribution="Poly Haven",
                role="hdri",
            ),
            AssetCredit(
                name="Brushed Metal Texture",
                license_id="cc-by-4.0",
                source_url="https://example.org/assets/brushed-metal",
                attribution="Jane Doe (CC BY 4.0)",
                role="texture",
            ),
        ],
    )
    assert [a.license_id for a in spec.assets] == ["CC0-1.0", "CC-BY-4.0"]
    credits = spec.credits_manifest()
    assert credits["seed"] == 42
    assert len(credits["assets"]) == 2


@pytest.mark.parametrize(
    "bad_license",
    [
        "all-rights-reserved",
        "CC-BY-NC-4.0",
        "CC-BY-SA-4.0",
        "MIT",
        "GPL-3.0",
        "proprietary",
        "unknown",
    ],
)
def test_shot_spec_refuses_disallowed_asset_licenses(bad_license: str) -> None:
    with pytest.raises(ValidationError, match="unsupported asset license"):
        ShotSpec(
            subject="Orbital sculpture",
            action="Rotate",
            assets=[
                {
                    "name": "External Asset",
                    "license_id": bad_license,
                    "source_url": "https://example.org/asset",
                    "attribution": "Author",
                }
            ],
        )


def test_shot_spec_refuses_cc_by_without_attribution_and_non_https_url() -> None:
    with pytest.raises(ValidationError, match="attribution is required"):
        AssetCredit(
            name="Attributed Mesh",
            license_id="cc-by-4.0",
            source_url="https://example.org/mesh",
            attribution="   ",
        )
    with pytest.raises(ValidationError, match="https://"):
        AssetCredit(
            name="HTTP Asset",
            license_id="cc0",
            source_url="http://example.org/mesh",
        )


def test_shot_spec_refuses_frame_cap_overflow_and_odd_resolution() -> None:
    with pytest.raises(ValidationError, match="per-shot cap"):
        ShotSpec(subject="Long shot", action="Rotate", duration_s=20.0, fps=60)
    with pytest.raises(ValidationError, match="even integers"):
        ShotSpec(subject="Odd res", action="Rotate", resolution_override=(101, 100))


# ---------- 2. Loop math & seam checks ----------


def test_loop_frame_plan_ranges_and_phase_wrapping() -> None:
    plan = build_loop_frame_plan(duration_s=2.0, fps=30, start_frame=10, loop=True, shutter_handles=2)
    assert plan.cycle_frames == 60
    assert plan.render_start_frame == 8
    assert plan.render_end_frame == 72  # F + N + handles
    assert plan.export_start_frame == 10
    assert plan.export_end_frame == 69  # F + N - 1
    assert len(plan.export_frame_numbers) == 60
    assert plan.seam_start_frame == 10
    assert plan.seam_end_frame == 70
    assert plan.phase(10) == pytest.approx(0.0)
    assert plan.phase(70) == pytest.approx(1.0)
    assert plan.wrapped_phase(70) == pytest.approx(0.0)
    assert wrap_phase(1.25) == pytest.approx(0.25)
    assert periodic_angle(1.0, cycles=2) == pytest.approx(4.0 * math.pi)
    assert tile_offset(0.0, 5.0, 2) == pytest.approx(0.0)
    assert tile_offset(1.0, 5.0, 2) == pytest.approx(0.0)


def test_quaternion_sign_continuity_and_double_cover_distance() -> None:
    q = (0.707107, 0.0, 0.707107, 0.0)
    neg_q = tuple(-x for x in q)
    fixed = quaternion_sign_continuous(neg_q, q)
    assert fixed == pytest.approx(q)
    assert quaternion_distance(q, neg_q) == pytest.approx(0.0, abs=1e-9)


def test_seam_check_passes_for_matching_frames_and_double_cover_quats(tmp_path: Path) -> None:
    img_a = tmp_path / "f1.png"
    img_b = tmp_path / "f2.png"
    Image.new("RGB", (16, 16), (40, 80, 120)).save(img_a)
    Image.new("RGB", (16, 16), (40, 80, 120)).save(img_b)

    state_a = {
        "objects": {
            "Hero": {
                "location": [0.0, 0.0, 1.45],
                "rotation_quaternion": [1.0, 0.0, 0.0, 0.0],
                "scale": [1.0, 1.0, 1.0],
            }
        },
        "camera": {
            "position": [0.0, -6.2, 1.6],
            "target": [0.0, 0.0, 1.35],
            "focus": [0.0, 0.0, 1.35],
            "lens_mm": 50.0,
            "roll_rad": 0.0,
        },
    }
    state_b = {
        "objects": {
            "Hero": {
                "location": [0.0, 0.0, 1.45],
                "rotation_quaternion": [-1.0, 0.0, 0.0, 0.0],  # double-cover sign flip is identical rotation
                "scale": [1.0, 1.0, 1.0],
            }
        },
        "camera": dict(state_a["camera"]),
    }

    res = evaluate_seam(
        frame_a=1,
        frame_b=61,
        image_a=img_a,
        image_b=img_b,
        state_a=state_a,
        state_b=state_b,
        pixel_threshold=0.02,
        transform_threshold=1e-4,
    )
    assert res.passed is True
    assert res.defects == []
    assert res.pixel_mae == 0.0
    assert res.max_transform_diff == 0.0


def test_seam_check_flags_pixel_and_transform_defects_above_threshold(tmp_path: Path) -> None:
    img_a = tmp_path / "a.png"
    img_b = tmp_path / "b.png"
    Image.new("RGB", (16, 16), (10, 10, 10)).save(img_a)
    Image.new("RGB", (16, 16), (220, 220, 220)).save(img_b)

    metrics = compare_images_rgb(img_a, img_b)
    assert metrics.mae > 0.8

    max_diff, per_obj = compare_seam_transforms(
        {"objects": {"Hero": {"location": [0.0, 0.0, 1.0]}}, "camera": {"roll_rad": 0.0}},
        {"objects": {"Hero": {"location": [0.25, 0.0, 1.0]}}, "camera": {"roll_rad": 0.1}},
    )
    assert max_diff == pytest.approx(0.25)
    assert per_obj["Hero"]["location"] == pytest.approx(0.25)
    assert per_obj["__camera__"]["roll_rad"] == pytest.approx(0.1)

    res = evaluate_seam(
        frame_a=1,
        frame_b=31,
        image_a=img_a,
        image_b=img_b,
        state_a={"objects": {"Hero": {"location": [0.0, 0.0, 1.0]}}},
        state_b={"objects": {"Hero": {"location": [0.25, 0.0, 1.0]}}},
        pixel_threshold=0.05,
        transform_threshold=1e-4,
    )
    assert res.passed is False
    assert any(d.startswith("seam_pixel_diff_exceeded:") for d in res.defects)
    assert any(d.startswith("seam_transform_diff_exceeded:") for d in res.defects)


# ---------- 3. Script generator & custom bpy AST safety ----------


@pytest.mark.parametrize(
    "subject_kind",
    ("kinetic_sculpture", "monolith", "orbital_rings", "prism_array", "studio_product"),
)
def test_script_generator_produces_valid_python_for_all_archetypes(subject_kind: str) -> None:
    spec = ShotSpec(
        subject=f"Test {subject_kind}",
        action="Continuous studio loop",
        subject_kind=subject_kind,  # type: ignore[arg-type]
        mood="dramatic",
        camera_moves=["figure_eight"],
    )
    script = generate_scene_script(spec)
    compile(script, "scene_render.py", "exec")
    assert "BLENDER_RENDER_SUMMARY:" in script
    assert "StudioCyclorama" in script
    assert "CamPosition" in script and "CamTarget" in script and "CamFocus" in script


def test_custom_bpy_validator_allows_safe_geometry_code() -> None:
    safe_code = """
import math
import bpy

def build_custom_hero(bpy, math, mathutils, spec):
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=0.4, location=(0.0, 0.0, 2.2))
"""
    validate_bpy_code(safe_code)
    spec = ShotSpec(subject="Custom icosphere", action="Hover", custom_bpy_code=safe_code)
    script = generate_scene_script(spec)
    compile(script, "scene_render.py", "exec")


@pytest.mark.parametrize(
    "unsafe_code",
    [
        "import os\nos.system('id')",
        "import subprocess\nsubprocess.run(['ls'])",
        "import urllib.request\nurllib.request.urlopen('https://example.com')",
        "from pathlib import Path\nPath('/tmp/pwn').write_text('x')",
        "open('/etc/passwd', 'r').read()",
        "eval('1 + 1')",
        "exec('x = 1')",
        "import bpy\nbpy.ops.wm.save_as_mainfile(filepath='/tmp/escape.blend')",
        "import bpy\nbpy.ops.wm.url_open(url='https://evil.example')",
        "x = ().__class__.__bases__[0].__subclasses__()",
        "def bad(:",
    ],
)
def test_custom_bpy_validator_refuses_unsafe_code(unsafe_code: str) -> None:
    with pytest.raises(UnsafeBpyCodeError):
        validate_bpy_code(unsafe_code)
    with pytest.raises((ValidationError, UnsafeBpyCodeError)):
        ShotSpec(subject="Bad", action="Escape", custom_bpy_code=unsafe_code)


# ---------- 4. Real headless Blender smoke test (tiny 32x18, 4 frames, EEVEE) ----------


@pytest.mark.skipif(find_blender_binary() is None, reason="Headless Blender binary not installed")
def test_real_headless_blender_tiny_eevee_smoke_and_resume(tmp_path: Path) -> None:
    spec = ShotSpec(
        subject="Tiny brass kinetic torus",
        action="Seamless 360 orbit",
        mood="cinematic",
        subject_kind="kinetic_sculpture",
        camera_moves=["orbit"],
        aspect="16:9",
        duration_s=0.4,
        fps=10,
        loop=True,
        quality="proxy",
        engine="eevee",
        samples=2,
        resolution_override=(32, 18),
        shutter_handles=0,
        breakdown=True,
        assets=[
            AssetCredit(
                name="Studio Small 09 HDRI",
                license_id="cc0",
                source_url="https://polyhaven.com/a/studio_small_09",
                attribution="Poly Haven",
                role="hdri",
            )
        ],
    )
    out_dir = tmp_path / "smoke_shot"
    result = render_blender_shot(spec, out_dir)

    assert result.output_mp4.is_file() and result.output_mp4.stat().st_size > 0
    assert result.breakdown_mp4 is not None and result.breakdown_mp4.is_file()
    assert result.blend_path.is_file() and result.blend_path.stat().st_size > 0
    assert result.render_settings_path.is_file()
    assert result.credits_path.is_file()
    assert result.verify_path.is_file()
    assert result.seam_start_png is not None and result.seam_start_png.is_file()
    assert result.seam_end_png is not None and result.seam_end_png.is_file()
    assert result.reopen_verified is True

    assert result.seam_check is not None
    assert result.seam_check.passed is True, result.seam_check.defects
    assert result.seam_check.max_transform_diff is not None and result.seam_check.max_transform_diff <= 1e-4

    assert result.movie_check.passed is True, result.movie_check.defects
    assert (result.movie_check.width, result.movie_check.height) == (32, 18)
    assert result.movie_check.frame_count == 4
    assert result.movie_check.fps == pytest.approx(10.0)
    assert result.movie_check.pix_fmt == "yuv420p"
    assert result.movie_check.color_range == "tv"
    assert result.movie_check.color_space == "bt709"
    assert result.movie_check.has_audio is True

    assert result.breakdown_movie_check is not None
    assert result.breakdown_movie_check.passed is True, result.breakdown_movie_check.defects

    credits_data = json.loads(result.credits_path.read_text(encoding="utf-8"))
    assert credits_data["assets"][0]["license_id"] == "CC0-1.0"

    # Resumable frame output: re-running in the same out_dir skips all existing frames.
    resumed = render_blender_shot(spec, out_dir, verify_reopen=False)
    assert resumed.blender_summary["rendered"] == 0
    assert resumed.blender_summary["skipped"] == 5  # F..F+N = 5 frames


# ---------- 5. Storyboard & Agentic Director `blender_3d` integration ----------


def test_storyboard_asset_ref_supports_blender_3d_kind() -> None:
    ref = AssetRef(
        generate_prompt="Kinetic metallic rings orbiting in dramatic studio lighting",
        kind="blender_3d",
        blender_shot={
            "subject": "Kinetic metallic rings",
            "action": "Harmonic counter-rotation",
            "aspect": "9:16",
            "duration_s": 3.0,
            "fps": 30,
        },
    )
    assert ref.kind == "blender_3d"
    assert ref.blender_shot is not None
    assert ref.blender_shot["subject"] == "Kinetic metallic rings"


def test_director_engine_handles_blender_3d_scene_kind_in_offline_mode(tmp_path: Path) -> None:
    class _BlenderBrain(FakeDirectorBrain):
        def write_beat_sheet(self, spec: DirectorRunSpec, style_frame: StyleFrame) -> tuple[str, list[BeatItem]]:
            title, beats = super().write_beat_sheet(spec, style_frame)
            beats[0] = BeatItem(
                beat_id="B1",
                act_index=1,
                act_mood="curious",
                title="3D Orbital Intro",
                narration="Notice how these nested brass rings lock into an exact repeating rhythm.",
                scene_kind="blender_3d",
                visual_intent="Brushed brass orbital rings rotating seamlessly in a dark studio",
                data_spec={
                    "blender_shot": {
                        "subject": "Brushed brass orbital rings",
                        "action": "Harmonic seamless rotation",
                        "subject_kind": "orbital_rings",
                        "mood": "cinematic",
                        "aspect": spec.format,
                        "duration_s": 2.0,
                        "fps": 12,
                    }
                },
                reveal_cue_word="rhythm",
            )
            return title, beats

    spec = DirectorRunSpec(
        brief="How orbital resonance keeps planetary moons synchronized over millions of years",
        format="16:9",
        target_duration_s=12,
        budget_usd=2.0,
        offline_fixture=True,
        fps=12,
    )
    engine = AgenticDirectorEngine(brain=_BlenderBrain())
    run_dir = tmp_path / "director_blender_run"
    result = engine.run(spec, output_dir=run_dir)
    assert result.status == "awaiting_approval"
    scenes = result.production_log.get("scenes") or []
    assert any(sc.get("kind") == "blender_3d" for sc in scenes)
    assert (run_dir / "output.mp4").is_file()
