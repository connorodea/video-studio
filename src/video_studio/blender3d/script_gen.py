"""Clean-room Blender (`bpy`) procedural studio script generator.

Turns a validated `ShotSpec` into a self-contained Python script executed ONLY inside a
separate headless Blender subprocess (`blender -b --factory-startup --python <script> -- ...`).
This module NEVER imports `bpy` into the Video Studio application process.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path
from typing import Any

from video_studio.blender3d.loop_math import LoopFramePlan, build_loop_frame_plan
from video_studio.blender3d.safety import validate_bpy_code
from video_studio.blender3d.spec import ShotSpec

# Self-contained clean-room Blender Python script template.
# Receives its runtime parameters exclusively via `--config <json_path>` inside the job directory.
_BLENDER_SCRIPT_TEMPLATE = '''"""Auto-generated clean-room Blender 3D loop studio script (Video Studio).

Executed strictly inside a headless Blender subprocess (`blender -b --factory-startup`).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
from pathlib import Path

import bmesh
import bpy
import mathutils


def _parse_args() -> argparse.Namespace:
    argv = sys.argv
    extra = argv[argv.index("--") + 1 :] if "--" in argv else []
    parser = argparse.ArgumentParser(description="Video Studio headless Blender 3D loop runner")
    parser.add_argument("--config", required=True, help="Path to render_config.json inside the job dir")
    parser.add_argument(
        "--pass",
        dest="render_pass",
        default="final",
        choices=("final", "solid", "wireframe", "lighting"),
        help="Render pass to execute",
    )
    parser.add_argument("--reopen-check", default="", help="Optional .blend file to re-open and verify")
    return parser.parse_args(extra)


def _clear_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def _select_engine(scene: bpy.types.Scene, preferred: str) -> str:
    enum_items = [item.identifier for item in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items]
    if preferred == "workbench":
        candidates = ("BLENDER_WORKBENCH", "BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "CYCLES")
    elif preferred == "cycles":
        candidates = ("CYCLES", "BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "BLENDER_WORKBENCH")
    else:
        candidates = ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "CYCLES", "BLENDER_WORKBENCH")

    for engine in candidates:
        if engine in enum_items:
            try:
                scene.render.engine = engine
                return engine
            except Exception:
                continue
    # Fallback: try direct assignment for engines registered dynamically (e.g. CYCLES / WORKBENCH)
    for engine in candidates:
        try:
            scene.render.engine = engine
            return engine
        except Exception:
            continue
    return scene.render.engine


def _configure_color_management(scene: bpy.types.Scene) -> None:
    try:
        scene.view_settings.view_transform = "AgX"
    except Exception:
        try:
            scene.view_settings.view_transform = "Filmic"
        except Exception:
            scene.view_settings.view_transform = "Standard"
    scene.view_settings.exposure = 0.0
    scene.view_settings.gamma = 1.0


def _make_material(
    name: str,
    color: tuple[float, float, float],
    *,
    metallic: float = 0.0,
    roughness: float = 0.35,
    emission_color: tuple[float, float, float] | None = None,
    emission_strength: float = 0.0,
    roughness_noise: bool = False,
) -> bpy.types.Material:
    mat = bpy.data.materials.new(name=name)
    if mat.node_tree is None:
        mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Base Color"].default_value = (color[0], color[1], color[2], 1.0)
    bsdf.inputs["Metallic"].default_value = metallic
    bsdf.inputs["Roughness"].default_value = roughness
    if emission_color is not None and emission_strength > 0.0:
        if "Emission Color" in bsdf.inputs:
            bsdf.inputs["Emission Color"].default_value = (
                emission_color[0],
                emission_color[1],
                emission_color[2],
                1.0,
            )
            bsdf.inputs["Emission Strength"].default_value = emission_strength
        elif "Emission" in bsdf.inputs:
            bsdf.inputs["Emission"].default_value = (
                emission_color[0],
                emission_color[1],
                emission_color[2],
                1.0,
            )
    if roughness_noise:
        tex_coord = nt.nodes.new("ShaderNodeTexCoord")
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 9.0
        noise.inputs["Detail"].default_value = 4.0
        ramp = nt.nodes.new("ShaderNodeMapRange")
        ramp.inputs["To Min"].default_value = max(0.05, roughness - 0.14)
        ramp.inputs["To Max"].default_value = min(0.95, roughness + 0.14)
        nt.links.new(tex_coord.outputs["Object"], noise.inputs["Vector"])
        nt.links.new(noise.outputs["Fac"], ramp.inputs["Value"])
        nt.links.new(ramp.outputs["Result"], bsdf.inputs["Roughness"])
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat


def _build_world(scene: bpy.types.Scene, bg_rgb: tuple[float, float, float]) -> None:
    world = bpy.data.worlds.new("StudioWorld")
    scene.world = world
    if world.node_tree is None:
        world.use_nodes = True
    nt = world.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputWorld")
    bg = nt.nodes.new("ShaderNodeBackground")
    bg.inputs["Color"].default_value = (bg_rgb[0], bg_rgb[1], bg_rgb[2], 1.0)
    bg.inputs["Strength"].default_value = 0.35
    nt.links.new(bg.outputs["Background"], out.inputs["Surface"])


def _add_bevel(obj: bpy.types.Object, width: float = 0.03, segments: int = 2) -> None:
    mod = obj.modifiers.new(name="Bevel", type="BEVEL")
    mod.width = width
    mod.segments = segments
    mod.limit_method = "ANGLE"


def _set_smooth(obj: bpy.types.Object) -> None:
    mesh = obj.data
    if isinstance(mesh, bpy.types.Mesh):
        for poly in mesh.polygons:
            poly.use_smooth = True


def _build_cyclorama_and_stage(
    collection: bpy.types.Collection,
    palette: dict,
) -> list[bpy.types.Object]:
    stage_objs: list[bpy.types.Object] = []
    floor_mat = _make_material(
        "StudioFloorMat",
        tuple(palette["floor_rgb"]),
        metallic=0.05,
        roughness=0.42,
        roughness_noise=True,
    )
    neg_fill_mat = _make_material(
        "NegativeFillMat",
        (0.008, 0.009, 0.012),
        metallic=0.0,
        roughness=0.95,
    )

    # Procedural curved cyclorama sweep built with bmesh (ground + curved backdrop wall).
    mesh = bpy.data.meshes.new("StudioCycloramaMesh")
    bm = bmesh.new()
    width = 16.0
    profile_pts: list[tuple[float, float]] = [(-8.0, 0.0), (2.5, 0.0)]
    radius = 3.5
    steps = 10
    for i in range(1, steps + 1):
        ang = -math.pi / 2.0 + (math.pi / 2.0) * (i / steps)
        y = 2.5 + radius * math.cos(ang)
        z = radius + radius * math.sin(ang)
        profile_pts.append((y, z))
    profile_pts.append((2.5 + radius, radius + 7.5))

    rows = []
    for y, z in profile_pts:
        v_left = bm.verts.new((-width / 2.0, y, z))
        v_right = bm.verts.new((width / 2.0, y, z))
        rows.append((v_left, v_right))
    for idx in range(len(rows) - 1):
        bm.faces.new((rows[idx][0], rows[idx][1], rows[idx + 1][1], rows[idx + 1][0]))
    bm.to_mesh(mesh)
    bm.free()

    cyc = bpy.data.objects.new("StudioCyclorama", mesh)
    cyc.data.materials.append(floor_mat)
    _set_smooth(cyc)
    collection.objects.link(cyc)
    stage_objs.append(cyc)

    # Bevelled studio plinth at origin (z = 0..0.18) for clean floor contact.
    bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=1.55, depth=0.18, location=(0.0, 0.0, 0.09))
    plinth = bpy.context.active_object
    plinth.name = "StudioPlinth"
    _add_bevel(plinth, width=0.025, segments=2)
    _set_smooth(plinth)
    plinth.data.materials.append(floor_mat)
    stage_objs.append(plinth)

    # Negative fill cards flanking the hero to sculpt contrast gradients.
    for side, name in ((-1.0, "NegativeFillLeft"), (1.0, "NegativeFillRight")):
        bpy.ops.mesh.primitive_plane_add(size=4.5, location=(side * 5.2, 0.4, 2.2))
        card = bpy.context.active_object
        card.name = name
        card.rotation_euler = (0.0, side * math.radians(82.0), 0.0)
        card.data.materials.append(neg_fill_mat)
        stage_objs.append(card)

    return stage_objs


def _add_area_light(
    collection: bpy.types.Collection,
    name: str,
    *,
    location: tuple[float, float, float],
    target: tuple[float, float, float],
    energy: float,
    color: tuple[float, float, float],
    size_x: float,
    size_y: float,
) -> bpy.types.Object:
    ldata = bpy.data.lights.new(name=name, type="AREA")
    ldata.shape = "RECTANGLE"
    ldata.size = size_x
    ldata.size_y = size_y
    ldata.energy = energy
    ldata.color = color
    lobj = bpy.data.objects.new(name=name, object_data=ldata)
    lobj.location = location
    direction = mathutils.Vector(target) - mathutils.Vector(location)
    lobj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    collection.objects.link(lobj)
    return lobj


def _build_studio_lights(collection: bpy.types.Collection, palette: dict) -> list[bpy.types.Object]:
    # Light-led studio setup: large soft key for gradients, narrow strip rim for specular glints, soft fill.
    key = _add_area_light(
        collection,
        "KeyAreaLight",
        location=(3.8, -3.6, 4.4),
        target=(0.0, 0.0, 1.3),
        energy=float(palette["key_energy"]),
        color=tuple(palette["key_rgb"]),
        size_x=3.2,
        size_y=2.2,
    )
    rim_strip = _add_area_light(
        collection,
        "RimStripLight",
        location=(-3.4, 2.8, 3.2),
        target=(0.0, 0.0, 1.3),
        energy=float(palette["rim_energy"]),
        color=tuple(palette["rim_rgb"]),
        size_x=0.35,
        size_y=3.6,
    )
    fill = _add_area_light(
        collection,
        "FillAreaLight",
        location=(-3.6, -2.8, 2.4),
        target=(0.0, 0.0, 1.2),
        energy=float(palette["fill_energy"]),
        color=tuple(palette["fill_rgb"]),
        size_x=2.8,
        size_y=2.0,
    )
    return [key, rim_strip, fill]


def _build_camera_rig(collection: bpy.types.Collection, primary_move: dict) -> dict[str, bpy.types.Object]:
    cam_pos = bpy.data.objects.new("CamPosition", None)
    cam_pos.empty_display_type = "PLAIN_AXES"
    collection.objects.link(cam_pos)

    cam_target = bpy.data.objects.new("CamTarget", None)
    cam_target.empty_display_type = "SPHERE"
    cam_target.location = (0.0, 0.0, 1.35)
    collection.objects.link(cam_target)

    cam_focus = bpy.data.objects.new("CamFocus", None)
    cam_focus.empty_display_type = "CUBE"
    cam_focus.location = (0.0, 0.0, 1.35)
    collection.objects.link(cam_focus)

    cam_aim = bpy.data.objects.new("CamAim", None)
    cam_aim.parent = cam_pos
    track = cam_aim.constraints.new(type="TRACK_TO")
    track.target = cam_target
    track.track_axis = "TRACK_NEGATIVE_Z"
    track.up_axis = "UP_Y"
    collection.objects.link(cam_aim)

    cam_data = bpy.data.cameras.new("StudioCamera")
    cam_data.lens = float(primary_move.get("lens_mm", 50.0))
    cam_data.sensor_width = 36.0
    cam_data.clip_start = 0.05
    cam_data.clip_end = 250.0
    cam_data.dof.use_dof = True
    cam_data.dof.focus_object = cam_focus
    cam_data.dof.aperture_fstop = 4.0

    cam_obj = bpy.data.objects.new("StudioCamera", cam_data)
    cam_obj.parent = cam_aim
    cam_obj.location = (0.0, 0.0, 0.0)
    collection.objects.link(cam_obj)
    bpy.context.scene.camera = cam_obj

    return {
        "position": cam_pos,
        "target": cam_target,
        "focus": cam_focus,
        "aim": cam_aim,
        "camera": cam_obj,
    }


def _build_hero(
    collection: bpy.types.Collection,
    spec: dict,
    palette: dict,
    rng: random.Random,
) -> tuple[list[bpy.types.Object], str]:
    kind = str(spec.get("subject_kind") or "kinetic_sculpture")
    primary_mat = _make_material(
        "HeroPrimaryMat",
        tuple(palette["primary_rgb"]),
        metallic=0.82,
        roughness=0.22,
        roughness_noise=True,
    )
    accent_mat = _make_material(
        "HeroAccentMat",
        tuple(palette["accent_rgb"]),
        metallic=0.35,
        roughness=0.16,
        emission_color=tuple(palette["accent_rgb"]),
        emission_strength=1.4,
    )
    ceramic_mat = _make_material(
        "HeroCeramicMat",
        (0.84, 0.85, 0.88),
        metallic=0.05,
        roughness=0.26,
        roughness_noise=True,
    )

    hero_objs: list[bpy.types.Object] = []

    if kind == "monolith":
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 1.45))
        slab = bpy.context.active_object
        slab.name = "HeroMonolith"
        slab.scale = (0.72, 0.24, 1.25)
        _add_bevel(slab, width=0.04, segments=3)
        _set_smooth(slab)
        slab.data.materials.append(primary_mat)
        hero_objs.append(slab)

        for idx in range(4):
            ang = idx * (math.pi / 2.0)
            bpy.ops.mesh.primitive_ico_sphere_add(
                subdivisions=2,
                radius=0.18,
                location=(1.2 * math.cos(ang), 1.2 * math.sin(ang), 1.45),
            )
            sat = bpy.context.active_object
            sat.name = f"HeroSatellite_{idx}"
            _set_smooth(sat)
            sat.data.materials.append(accent_mat if idx % 2 == 0 else ceramic_mat)
            hero_objs.append(sat)

    elif kind == "orbital_rings":
        for idx, (maj, min_r) in enumerate(((1.18, 0.055), (0.88, 0.05), (0.58, 0.045))):
            bpy.ops.mesh.primitive_torus_add(
                major_segments=48,
                minor_segments=18,
                major_radius=maj,
                minor_radius=min_r,
                location=(0.0, 0.0, 1.45),
            )
            ring = bpy.context.active_object
            ring.name = f"HeroRing_{idx}"
            _set_smooth(ring)
            ring.data.materials.append(primary_mat if idx != 1 else ceramic_mat)
            hero_objs.append(ring)

        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=3, radius=0.28, location=(0.0, 0.0, 1.45))
        core = bpy.context.active_object
        core.name = "HeroCore"
        _set_smooth(core)
        core.data.materials.append(accent_mat)
        hero_objs.append(core)

    elif kind == "prism_array":
        count = 8
        for idx in range(count):
            ang = 2.0 * math.pi * idx / count
            bpy.ops.mesh.primitive_cylinder_add(
                vertices=6,
                radius=0.19,
                depth=0.95,
                location=(1.05 * math.cos(ang), 1.05 * math.sin(ang), 1.35),
            )
            prism = bpy.context.active_object
            prism.name = f"HeroPrism_{idx}"
            _add_bevel(prism, width=0.025, segments=2)
            _set_smooth(prism)
            prism.data.materials.append(primary_mat if idx % 2 == 0 else accent_mat)
            hero_objs.append(prism)

    elif kind == "studio_product":
        bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=0.58, depth=1.35, location=(0.0, 0.0, 1.05))
        body = bpy.context.active_object
        body.name = "HeroProductBody"
        _add_bevel(body, width=0.05, segments=3)
        _set_smooth(body)
        body.data.materials.append(ceramic_mat)
        hero_objs.append(body)

        bpy.ops.mesh.primitive_torus_add(
            major_segments=48,
            minor_segments=18,
            major_radius=0.92,
            minor_radius=0.045,
            location=(0.0, 0.0, 1.35),
        )
        halo = bpy.context.active_object
        halo.name = "HeroProductHalo"
        _set_smooth(halo)
        halo.data.materials.append(accent_mat)
        hero_objs.append(halo)

    else:
        # Default: kinetic_sculpture — bevelled central torus, inner core, and orbital spheres.
        bpy.ops.mesh.primitive_torus_add(
            major_segments=48,
            minor_segments=20,
            major_radius=0.95,
            minor_radius=0.14,
            location=(0.0, 0.0, 1.45),
        )
        outer = bpy.context.active_object
        outer.name = "HeroSculptureOuter"
        _set_smooth(outer)
        outer.data.materials.append(primary_mat)
        hero_objs.append(outer)

        bpy.ops.mesh.primitive_cube_add(size=0.68, location=(0.0, 0.0, 1.45))
        inner = bpy.context.active_object
        inner.name = "HeroSculptureInner"
        _add_bevel(inner, width=0.06, segments=3)
        _set_smooth(inner)
        inner.data.materials.append(ceramic_mat)
        hero_objs.append(inner)

        for idx in range(3):
            ang = 2.0 * math.pi * idx / 3.0 + rng.uniform(0.0, 0.01)
            bpy.ops.mesh.primitive_uv_sphere_add(
                segments=24,
                ring_count=16,
                radius=0.16,
                location=(1.35 * math.cos(ang), 1.35 * math.sin(ang), 1.45),
            )
            orb = bpy.context.active_object
            orb.name = f"HeroOrb_{idx}"
            _set_smooth(orb)
            orb.data.materials.append(accent_mat)
            hero_objs.append(orb)

    return hero_objs, kind


def _run_custom_bpy_hook(custom_code: str, spec: dict, hero_objs: list[bpy.types.Object]) -> None:
    if not custom_code or not custom_code.strip():
        return
    safe_builtins = {
        "abs": abs,
        "all": all,
        "any": any,
        "bool": bool,
        "dict": dict,
        "enumerate": enumerate,
        "float": float,
        "int": int,
        "len": len,
        "list": list,
        "max": max,
        "min": min,
        "pow": pow,
        "range": range,
        "round": round,
        "set": set,
        "sorted": sorted,
        "str": str,
        "sum": sum,
        "tuple": tuple,
        "zip": zip,
    }
    ns = {
        "__builtins__": safe_builtins,
        "bpy": bpy,
        "bmesh": bmesh,
        "mathutils": mathutils,
        "math": math,
        "random": random,
        "spec": spec,
        "hero_objs": hero_objs,
    }
    exec(compile(custom_code, "<custom_bpy_code>", "exec"), ns, ns)
    builder = ns.get("build_custom_hero")
    if callable(builder):
        builder(bpy, math, mathutils, spec)


def _apply_pass_overrides(
    scene: bpy.types.Scene,
    render_pass: str,
    hero_objs: list[bpy.types.Object],
    stage_objs: list[bpy.types.Object],
) -> None:
    if render_pass == "final":
        return
    if render_pass == "solid":
        _select_engine(scene, "workbench")
        try:
            scene.display.shading.light = "STUDIO"
            scene.display.shading.color_type = "MATERIAL"
        except Exception:
            pass
        clay = _make_material("SolidClayMat", (0.64, 0.67, 0.72), metallic=0.0, roughness=0.72)
        for obj in hero_objs:
            if obj.type == "MESH":
                obj.data.materials.clear()
                obj.data.materials.append(clay)
    elif render_pass == "wireframe":
        _select_engine(scene, "eevee")
        wire_mat = _make_material(
            "WireframeMat",
            (0.18, 0.86, 0.98),
            metallic=0.0,
            roughness=0.2,
            emission_color=(0.18, 0.86, 0.98),
            emission_strength=2.5,
        )
        dark_stage = _make_material("WireStageMat", (0.012, 0.016, 0.024), metallic=0.0, roughness=0.95)
        for obj in stage_objs:
            if obj.type == "MESH":
                obj.data.materials.clear()
                obj.data.materials.append(dark_stage)
        for obj in hero_objs:
            if obj.type == "MESH":
                obj.data.materials.clear()
                obj.data.materials.append(wire_mat)
                mod = obj.modifiers.new(name="BreakdownWireframe", type="WIREFRAME")
                mod.thickness = 0.018
                mod.use_replace = True
    elif render_pass == "lighting":
        _select_engine(scene, "eevee")
        grey = _make_material("LightingGreyMat", (0.5, 0.5, 0.5), metallic=0.0, roughness=0.82)
        for obj in hero_objs + stage_objs:
            if obj.type == "MESH":
                obj.data.materials.clear()
                obj.data.materials.append(grey)


def _evaluate_frame(
    frame: int,
    *,
    start_frame: int,
    cycle_frames: int,
    loop: bool,
    hero_kind: str,
    hero_objs: list[bpy.types.Object],
    cam_rig: dict[str, bpy.types.Object],
    camera_moves: list[dict],
) -> None:
    t = (frame - start_frame) / float(cycle_frames)
    tau = 2.0 * math.pi * t
    # Animate hero with exact periodic integer-turn harmonics so t=0 and t=1 match identically.
    if hero_kind == "monolith":
        for idx, obj in enumerate(hero_objs):
            if idx == 0:
                obj.location = (0.0, 0.0, 1.45 + 0.14 * math.sin(tau))
                obj.rotation_euler = (0.12 * math.sin(tau), 0.08 * math.cos(tau), tau if loop else 0.65 * tau)
            else:
                ang = (idx - 1) * (math.pi / 2.0) + tau
                obj.location = (
                    1.25 * math.cos(ang),
                    1.25 * math.sin(ang),
                    1.45 + 0.25 * math.sin(tau + idx * math.pi / 2.0),
                )
                obj.rotation_euler = (tau, 0.0, ang)
    elif hero_kind == "orbital_rings":
        for idx, obj in enumerate(hero_objs):
            if obj.name == "HeroCore":
                pulse = 1.0 + 0.08 * math.sin(2.0 * tau)
                obj.scale = (pulse, pulse, pulse)
                obj.rotation_euler = (tau, tau, 0.0)
            else:
                mult = idx + 1
                obj.rotation_euler = (mult * tau, (idx % 2) * tau, (2 - (idx % 2)) * tau)
    elif hero_kind == "prism_array":
        n = max(1, len(hero_objs))
        for idx, obj in enumerate(hero_objs):
            base_ang = 2.0 * math.pi * idx / n
            ang = base_ang + (tau if loop else 0.5 * tau)
            wave = 0.28 * math.sin(tau - base_ang)
            obj.location = (1.05 * math.cos(ang), 1.05 * math.sin(ang), 1.35 + wave)
            obj.rotation_euler = (0.25 * math.sin(tau + base_ang), 0.0, ang)
    elif hero_kind == "studio_product":
        if hero_objs:
            hero_objs[0].rotation_euler = (0.0, 0.0, tau if loop else 0.5 * tau)
            hero_objs[0].location = (0.0, 0.0, 1.05 + 0.06 * math.sin(tau))
        if len(hero_objs) > 1:
            hero_objs[1].rotation_euler = (0.35 * math.sin(tau), 0.35 * math.cos(tau), 2.0 * tau)
    else:
        for idx, obj in enumerate(hero_objs):
            if idx == 0:
                obj.rotation_euler = (tau, 0.5 * math.sin(tau), tau)
                obj.location = (0.0, 0.0, 1.45 + 0.10 * math.sin(tau))
            elif idx == 1:
                obj.rotation_euler = (-tau, tau, 0.0)
            else:
                base_ang = 2.0 * math.pi * (idx - 2) / max(1, len(hero_objs) - 2)
                ang = base_ang + tau
                obj.location = (
                    1.35 * math.cos(ang),
                    1.35 * math.sin(ang),
                    1.45 + 0.22 * math.sin(2.0 * tau + base_ang),
                )

    # Separated camera rig evaluation (position, target, focus, lens, roll) with overhead up-vector guard.
    move_spec = camera_moves[0] if camera_moves else {"move": "orbit", "distance": 6.2, "elevation": 1.6}
    move = str(move_spec.get("move") or "orbit")
    dist = float(move_spec.get("distance", 6.2))
    elev = float(move_spec.get("elevation", 1.6))
    lens_mm = float(move_spec.get("lens_mm", 50.0))
    roll_deg = float(move_spec.get("roll_deg", 0.0))
    cycles = int(move_spec.get("cycles", 1))
    cam_tau = 2.0 * math.pi * cycles * t

    if move == "orbit":
        px = dist * math.sin(cam_tau)
        py = -dist * math.cos(cam_tau)
        pz = elev + 0.25 * math.sin(cam_tau)
    elif move == "dolly":
        d = dist * (1.0 - 0.18 * math.sin(cam_tau))
        px = 0.45 * math.sin(cam_tau)
        py = -d
        pz = elev
    elif move == "reveal":
        px = 0.85 * math.sin(cam_tau)
        py = -dist * (0.95 + 0.12 * math.cos(cam_tau))
        pz = elev + 0.55 * (1.0 - math.cos(cam_tau)) * 0.5
    elif move == "crane":
        px = 0.65 * math.sin(cam_tau)
        py = -dist
        pz = elev + 0.85 * math.sin(cam_tau)
    elif move == "push_pull":
        px = 0.0
        py = -dist * (1.0 - 0.22 * math.sin(cam_tau))
        pz = elev
    elif move == "figure_eight":
        px = dist * 0.45 * math.sin(cam_tau)
        py = -dist * (0.95 + 0.10 * math.cos(2.0 * cam_tau))
        pz = elev + 0.35 * math.sin(2.0 * cam_tau)
    else:  # static
        px, py, pz = 0.0, -dist, elev

    # Guard against up-vector flip directly overhead of target.
    target_vec = mathutils.Vector((0.0, 0.0, 1.35))
    horiz = math.hypot(px - target_vec.x, py - target_vec.y)
    if horiz < 0.15:
        py = target_vec.y - 0.15

    cam_rig["position"].location = (px, py, pz)
    cam_rig["target"].location = tuple(target_vec)
    cam_rig["focus"].location = tuple(target_vec)
    cam_rig["camera"].data.lens = lens_mm
    cam_rig["camera"].rotation_euler = (0.0, 0.0, math.radians(roll_deg) * math.cos(cam_tau))


def _capture_state(
    hero_objs: list[bpy.types.Object],
    cam_rig: dict[str, bpy.types.Object],
    prev_quats: dict[str, tuple[float, float, float, float]],
) -> dict:
    depsgraph = bpy.context.evaluated_depsgraph_get()
    depsgraph.update()
    objects_state: dict[str, dict] = {}
    for obj in hero_objs:
        ev = obj.evaluated_get(depsgraph)
        loc, quat, scale = ev.matrix_world.decompose()
        q = (float(quat.w), float(quat.x), float(quat.y), float(quat.z))
        prev = prev_quats.get(obj.name)
        if prev is not None and sum(a * b for a, b in zip(q, prev)) < 0.0:
            q = (-q[0], -q[1], -q[2], -q[3])
        prev_quats[obj.name] = q
        objects_state[obj.name] = {
            "location": [round(float(loc.x), 6), round(float(loc.y), 6), round(float(loc.z), 6)],
            "rotation_quaternion": [round(x, 6) for x in q],
            "scale": [round(float(scale.x), 6), round(float(scale.y), 6), round(float(scale.z), 6)],
        }

    cam_obj = cam_rig["camera"]
    pos = cam_rig["position"].location
    tgt = cam_rig["target"].location
    foc = cam_rig["focus"].location
    focus_dist = (mathutils.Vector(pos) - mathutils.Vector(foc)).length
    return {
        "objects": objects_state,
        "camera": {
            "position": [round(float(pos.x), 6), round(float(pos.y), 6), round(float(pos.z), 6)],
            "target": [round(float(tgt.x), 6), round(float(tgt.y), 6), round(float(tgt.z), 6)],
            "focus": [round(float(foc.x), 6), round(float(foc.y), 6), round(float(foc.z), 6)],
            "lens_mm": round(float(cam_obj.data.lens), 6),
            "roll_rad": round(float(cam_obj.rotation_euler.z), 6),
            "focus_distance": round(float(focus_dist), 6),
        },
    }


def main() -> None:
    args = _parse_args()
    if args.reopen_check:
        bpy.ops.wm.open_mainfile(filepath=args.reopen_check)
        print(
            json.dumps(
                {
                    "reopen_ok": True,
                    "objects": len(bpy.data.objects),
                    "camera": bpy.context.scene.camera.name if bpy.context.scene.camera else None,
                }
            )
        )
        return

    cfg_path = Path(args.config).resolve()
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    spec = cfg["spec"]
    plan = cfg["plan"]
    palette = cfg["palette"]
    width, height = int(cfg["width"]), int(cfg["height"])
    samples = int(cfg["samples"])
    out_dir = Path(cfg["out_dir"]).resolve()
    frames_dir = out_dir / "frames" / args.render_pass
    frames_dir.mkdir(parents=True, exist_ok=True)

    _clear_scene()
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0
    _configure_color_management(scene)

    active_engine = _select_engine(scene, str(cfg.get("engine_preference", "eevee")))
    if active_engine == "CYCLES":
        scene.cycles.device = "CPU"
        scene.cycles.samples = samples
        if hasattr(scene.cycles, "use_denoising"):
            scene.cycles.use_denoising = False
    elif hasattr(scene, "eevee"):
        if hasattr(scene.eevee, "taa_render_samples"):
            scene.eevee.taa_render_samples = samples

    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.render.fps = int(plan["fps"])
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.use_motion_blur = False

    _build_world(scene, tuple(palette["bg_rgb"]))
    collection = scene.collection
    stage_objs = _build_cyclorama_and_stage(collection, palette)
    _build_studio_lights(collection, palette)
    camera_moves = list(spec.get("camera_moves") or [{"move": "orbit"}])
    cam_rig = _build_camera_rig(collection, camera_moves[0])
    rng = random.Random(int(spec.get("seed", 42)))
    hero_objs, hero_kind = _build_hero(collection, spec, palette, rng)
    _run_custom_bpy_hook(str(spec.get("custom_bpy_code") or ""), spec, hero_objs)
    _apply_pass_overrides(scene, args.render_pass, hero_objs, stage_objs)

    start_frame = int(plan["start_frame"])
    cycle_frames = int(plan["cycle_frames"])
    loop = bool(plan["loop"])
    seam_start = int(plan["seam_start_frame"])
    seam_end = int(plan["seam_end_frame"])

    if args.render_pass == "final":
        frame_numbers = [int(f) for f in plan["render_frame_numbers"]]
        scene.frame_start = int(plan["export_start_frame"])
        scene.frame_end = int(plan["export_end_frame"])
        _evaluate_frame(
            start_frame,
            start_frame=start_frame,
            cycle_frames=cycle_frames,
            loop=loop,
            hero_kind=hero_kind,
            hero_objs=hero_objs,
            cam_rig=cam_rig,
            camera_moves=camera_moves,
        )
        blend_path = out_dir / "scene.blend"
        bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))
    else:
        frame_numbers = [int(f) for f in plan["export_frame_numbers"]]

    rendered_count = 0
    skipped_count = 0
    prev_quats: dict[str, tuple[float, float, float, float]] = {}
    seam_states: dict[str, dict] = {}

    for frame in frame_numbers:
        _evaluate_frame(
            frame,
            start_frame=start_frame,
            cycle_frames=cycle_frames,
            loop=loop,
            hero_kind=hero_kind,
            hero_objs=hero_objs,
            cam_rig=cam_rig,
            camera_moves=camera_moves,
        )
        scene.frame_set(frame)
        if args.render_pass == "final" and frame in (seam_start, seam_end):
            seam_states[str(frame)] = _capture_state(hero_objs, cam_rig, prev_quats)

        tag = f"m{abs(frame):05d}" if frame < 0 else f"{frame:05d}"
        out_png = frames_dir / f"frame_{tag}.png"
        if out_png.is_file() and out_png.stat().st_size > 0:
            skipped_count += 1
            continue

        scene.render.filepath = str(out_png)
        bpy.ops.render.render(write_still=True)
        rendered_count += 1

    if args.render_pass == "final":
        seam_state_path = out_dir / "seam_state.json"
        seam_state_path.write_text(json.dumps(seam_states, indent=2), encoding="utf-8")

    summary = {
        "pass": args.render_pass,
        "engine": scene.render.engine,
        "blender_version": list(bpy.app.version),
        "width": width,
        "height": height,
        "samples": samples,
        "rendered": rendered_count,
        "skipped": skipped_count,
        "total_frames": len(frame_numbers),
    }
    print("BLENDER_RENDER_SUMMARY:" + json.dumps(summary))


if __name__ == "__main__":
    main()
'''


def frame_filename(frame: int) -> str:
    """Canonical filename for frame index ``frame`` (supports handle frames <= 0 cleanly)."""
    tag = f"m{abs(frame):05d}" if frame < 0 else f"{frame:05d}"
    return f"frame_{tag}.png"


def generate_scene_script(spec: ShotSpec) -> str:
    """Generate a complete, syntactically verified headless Blender Python script for ``spec``."""
    if spec.custom_bpy_code is not None:
        validate_bpy_code(spec.custom_bpy_code)
    script = textwrap.dedent(_BLENDER_SCRIPT_TEMPLATE).lstrip()
    compile(script, "scene_render.py", "exec")
    return script


def build_render_config(
    spec: ShotSpec,
    out_dir: Path,
    *,
    plan: LoopFramePlan | None = None,
) -> dict[str, Any]:
    """Serialize all deterministic render parameters passed to the headless Blender script."""
    frame_plan = plan or build_loop_frame_plan(
        duration_s=spec.duration_s,
        fps=spec.fps,
        start_frame=spec.start_frame,
        loop=spec.loop,
        shutter_handles=spec.shutter_handles,
    )
    width, height = spec.target_resolution()
    return {
        "spec": spec.model_dump(mode="json"),
        "plan": {
            **frame_plan.to_dict(),
            "render_frame_numbers": frame_plan.render_frame_numbers,
            "export_frame_numbers": frame_plan.export_frame_numbers,
        },
        "palette": spec.resolved_palette(),
        "width": width,
        "height": height,
        "samples": spec.resolved_samples(),
        "engine_preference": spec.resolved_engine_preference(),
        "out_dir": str(out_dir.resolve()),
    }


def write_scene_bundle(
    spec: ShotSpec,
    out_dir: Path,
    *,
    plan: LoopFramePlan | None = None,
) -> tuple[Path, Path, LoopFramePlan]:
    """Write ``scene_render.py``, ``render_config.json``, ``render_settings.json``, and ``credits.json``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    frame_plan = plan or build_loop_frame_plan(
        duration_s=spec.duration_s,
        fps=spec.fps,
        start_frame=spec.start_frame,
        loop=spec.loop,
        shutter_handles=spec.shutter_handles,
    )
    script_source = generate_scene_script(spec)
    config = build_render_config(spec, out_dir, plan=frame_plan)

    script_path = out_dir / "scene_render.py"
    config_path = out_dir / "render_config.json"
    settings_path = out_dir / "render_settings.json"
    credits_path = out_dir / "credits.json"

    script_path.write_text(script_source, encoding="utf-8")
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    settings_path.write_text(
        json.dumps(
            {
                "aspect": spec.aspect,
                "width": config["width"],
                "height": config["height"],
                "fps": frame_plan.fps,
                "duration_s": frame_plan.duration_s,
                "loop": spec.loop,
                "quality": spec.quality,
                "engine_preference": config["engine_preference"],
                "samples": config["samples"],
                "seed": spec.seed,
                "breakdown": spec.breakdown,
                "plan": frame_plan.to_dict(),
                "color_range": "tv",
                "color_space": "bt709",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    credits_path.write_text(json.dumps(spec.credits_manifest(), indent=2), encoding="utf-8")
    return script_path, config_path, frame_plan
