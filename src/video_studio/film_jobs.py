"""Async job runners for the film workflow, style comparisons, and cinematic shot reference-frame gates."""

from __future__ import annotations

import base64
import json
import shutil
import uuid
from pathlib import Path
from typing import Any

from video_studio import film as film_mod
from video_studio import film_llm, film_renderer, shot_gate
from video_studio.film import FilmScene, FilmState, FilmThumbnailConcept, default_test_scenes, enforce_text_rules
from video_studio.film_styles import DEFAULT_STYLE_TEST_STYLES, normalize_style_id
from video_studio.render import RenderError
from video_studio.storage import job_dir
from video_studio.studio import usage as meter
from video_studio.style_bible import StyleBibleConfig


def _write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    return path


def _load_owned_film(ctx) -> FilmState:
    fid = ctx.options.get("film_id")
    if not fid:
        raise RenderError("missing film_id in job options")
    state = film_mod.load_film(ctx.settings.data_dir, ctx.job.tenant_id, uuid.UUID(str(fid)))
    if state is None:
        raise RenderError(f"film {fid} not found")
    return state


def _existing_film_preview(ctx, state: FilmState) -> Path | None:
    """Return an existing rendered preview PNG for this film/job if one is already on disk."""
    candidates = [
        film_mod.film_dir(ctx.settings.data_dir, ctx.job.tenant_id, uuid.UUID(state.id)) / "preview.png",
    ]
    if state.latest_render_job_id:
        candidates.append(
            job_dir(ctx.settings.data_dir, ctx.job.tenant_id, uuid.UUID(state.latest_render_job_id)) / "preview.png"
        )
    for path in candidates:
        if path.is_file():
            return path
    return None


def run_film_ideas(ctx) -> dict[str, Any]:
    ctx.stage("ideas", 0.15, "generating film ideas")
    image_bytes: bytes | None = None
    ref_b64 = ctx.options.get("reference_image_b64")
    if ref_b64:
        image_bytes = base64.b64decode(ref_b64)
    count = int(ctx.options.get("count", 10))
    ideas = film_llm.generate_film_ideas(
        ctx.settings,
        reference_image=image_bytes,
        topic_hint=str(ctx.options.get("topic_hint", "")),
        style_bible=ctx.options.get("style_bible"),
        count=count,
    )
    rows = [i.model_dump(mode="json") for i in ideas]
    _write_json(ctx.dir / "ideas.json", {"ideas": rows, "reference_used": image_bytes is not None})
    return {
        "ideas": rows,
        "count": len(rows),
        "reference_used": image_bytes is not None,
        "fact_check_flagged": sum(1 for i in ideas if i.fact_check_required),
        "usage": [],
    }


def run_film_plan(ctx) -> dict[str, Any]:
    state = _load_owned_film(ctx)
    mode = ctx.options.get("mode", "plan")
    ctx.stage("plan", 0.2, "revising scene list" if mode == "revise" else "planning scene list")

    explicit_scenes = ctx.options.get("scenes")
    if explicit_scenes is not None:
        parsed = [FilmScene.model_validate(s) for s in explicit_scenes]
        scenes = enforce_text_rules(parsed, state.style_bible)
        new_title = str(ctx.options.get("title") or state.title)
    elif mode == "revise":
        notes = str(ctx.options.get("notes") or "")
        revised = film_llm.revise_film_scenes(ctx.settings, film=state, notes=notes)
        scenes = revised.scenes
        new_title = revised.title
        state.revision += 1
        state.history.append({"revision": state.revision, "action": "revise", "notes": notes})
    else:
        planned = film_llm.plan_film_scenes(
            ctx.settings,
            idea=state.idea,
            title=ctx.options.get("title"),
            style_bible={"name": state.title, "config": state.style_bible},
            duration_s=ctx.options.get("duration_s"),
        )
        scenes = planned.scenes
        new_title = planned.title
        state.history.append({"revision": state.revision, "action": "plan", "notes": "initial scene plan"})

    state.title = new_title
    state.scenes = scenes
    state.status = "awaiting_approval"
    state.latest_plan_job_id = str(ctx.job.id)
    film_mod.save_film(ctx.settings.data_dir, ctx.job.tenant_id, state)

    payload = state.model_dump(mode="json")
    _write_json(ctx.dir / "film.json", payload)
    _write_json(ctx.dir / "scenes.json", [s.model_dump(mode="json") for s in scenes])
    return {
        "film_id": state.id,
        "title": state.title,
        "status": state.status,
        "revision": state.revision,
        "scene_count": len(scenes),
        "duration_s": state.total_duration_s,
        "scenes": [s.model_dump(mode="json") for s in scenes],
        "usage": [],
    }


def run_film_render(ctx) -> dict[str, Any]:
    state = _load_owned_film(ctx)
    if state.status == "awaiting_approval":
        raise RenderError("film plan is awaiting_approval; approve it before rendering")
    if not state.scenes:
        raise RenderError("film has no scenes to render")

    skip_gate = bool(ctx.options.get("skip_frame_gate", False))
    shot_id = str(ctx.options.get("shot_id") or "film_main")
    spec_sha = state.spec_digest()
    cfg = StyleBibleConfig.model_validate(state.style_bible)
    expected_size = (cfg.format.width, cfg.format.height)

    if not skip_gate:
        existing_gate = shot_gate.find_matching_gate(
            ctx.settings.data_dir,
            ctx.job.tenant_id,
            shot_id=shot_id,
            spec_sha256=spec_sha,
            film_id=state.id,
        )
        if existing_gate is None or existing_gate.status != "approved":
            ctx.stage("frame_gate", 0.25, "rendering reference test frame")
            gate = shot_gate.prepare_reference_frame(
                ctx.settings.data_dir,
                ctx.job.tenant_id,
                shot_id=shot_id,
                spec_sha256=spec_sha,
                render_fn=lambda dest: Path(
                    film_renderer.render_reference_frame(
                        state.scenes,
                        style_id=state.style_id,
                        style_bible=state.style_bible,
                        out_png=dest,
                    )["path"]
                ),
                expected_size=expected_size,
                film_id=state.id,
                existing_preview=_existing_film_preview(ctx, state),
            )
            shutil.copy2(gate.frame_path, ctx.dir / "reference_frame.png")
            state.frame_gate_id = gate.id
            film_mod.save_film(ctx.settings.data_dir, ctx.job.tenant_id, state)
            _write_json(ctx.dir / "film.json", state.model_dump(mode="json"))
            return {
                "film_id": state.id,
                "status": state.status,
                "gate_status": "awaiting_frame_approval",
                "frame_gate": shot_gate.gate_summary(gate),
                "reused_preview": gate.reused_preview,
                "usage": [],
            }

    state.status = "rendering"
    film_mod.save_film(ctx.settings.data_dir, ctx.job.tenant_id, state)
    ctx.stage("render", 0.1, "rendering animated film")
    out_mp4 = ctx.dir / "output.mp4"
    info = film_renderer.render_film(
        state.scenes,
        style_id=state.style_id,
        style_bible=state.style_bible,
        out_mp4=out_mp4,
        work_dir=ctx.dir / "work",
        on_progress=lambda frac, detail: ctx.on_progress(0.1 + 0.85 * frac, detail),
    )

    fdir = film_mod.film_dir(ctx.settings.data_dir, ctx.job.tenant_id, uuid.UUID(state.id))
    fdir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(out_mp4, fdir / "latest.mp4")
    if (ctx.dir / "preview.png").is_file():
        shutil.copy2(ctx.dir / "preview.png", fdir / "preview.png")

    state.status = "rendered"
    state.latest_render_job_id = str(ctx.job.id)
    state.history.append({"revision": state.revision, "action": "render", "job_id": str(ctx.job.id)})
    film_mod.save_film(ctx.settings.data_dir, ctx.job.tenant_id, state)
    _write_json(ctx.dir / "film.json", state.model_dump(mode="json"))
    _write_json(ctx.dir / "scenes.json", [s.model_dump(mode="json") for s in state.scenes])

    return {
        "film_id": state.id,
        "status": state.status,
        "revision": state.revision,
        "gate_status": "skipped" if skip_gate else "approved",
        **info,
        "usage": [meter.charge("renders", 1.0)],
    }


def run_film_fix(ctx) -> dict[str, Any]:
    state = _load_owned_film(ctx)
    notes = str(ctx.options.get("notes") or "")
    ctx.stage("fix", 0.15, "applying director fix notes")

    revised = film_llm.revise_film_scenes(ctx.settings, film=state, notes=notes)
    state.title = revised.title
    state.scenes = revised.scenes
    state.revision += 1
    state.history.append({"revision": state.revision, "action": "fix", "notes": notes})

    if not ctx.options.get("auto_render", True):
        state.status = "approved"
        film_mod.save_film(ctx.settings.data_dir, ctx.job.tenant_id, state)
        _write_json(ctx.dir / "film.json", state.model_dump(mode="json"))
        _write_json(ctx.dir / "scenes.json", [s.model_dump(mode="json") for s in state.scenes])
        return {
            "film_id": state.id,
            "status": state.status,
            "revision": state.revision,
            "scene_count": len(state.scenes),
            "usage": [],
        }

    ctx.stage("render", 0.35, "re-rendering after fix")
    out_mp4 = ctx.dir / "output.mp4"
    info = film_renderer.render_film(
        state.scenes,
        style_id=state.style_id,
        style_bible=state.style_bible,
        out_mp4=out_mp4,
        work_dir=ctx.dir / "work",
        on_progress=lambda frac, detail: ctx.on_progress(0.35 + 0.6 * frac, detail),
    )
    fdir = film_mod.film_dir(ctx.settings.data_dir, ctx.job.tenant_id, uuid.UUID(state.id))
    shutil.copy2(out_mp4, fdir / "latest.mp4")
    if (ctx.dir / "preview.png").is_file():
        shutil.copy2(ctx.dir / "preview.png", fdir / "preview.png")

    state.status = "rendered"
    state.latest_render_job_id = str(ctx.job.id)
    film_mod.save_film(ctx.settings.data_dir, ctx.job.tenant_id, state)
    _write_json(ctx.dir / "film.json", state.model_dump(mode="json"))
    _write_json(ctx.dir / "scenes.json", [s.model_dump(mode="json") for s in state.scenes])
    return {
        "film_id": state.id,
        "status": state.status,
        "revision": state.revision,
        "notes": notes,
        **info,
        "usage": [meter.charge("renders", 1.0)],
    }


def run_film_export(ctx) -> dict[str, Any]:
    state = _load_owned_film(ctx)
    if state.status == "awaiting_approval":
        raise RenderError("film must be approved before exporting")
    if not state.scenes:
        raise RenderError("film has no scenes to export")

    ctx.stage("export", 0.2, "exporting master film")
    fdir = film_mod.film_dir(ctx.settings.data_dir, ctx.job.tenant_id, uuid.UUID(state.id))
    latest_mp4 = fdir / "latest.mp4"
    out_mp4 = ctx.dir / "output.mp4"

    if latest_mp4.is_file() and state.status in ("rendered", "exported"):
        ctx.dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(latest_mp4, out_mp4)
        cfg = StyleBibleConfig.model_validate(state.style_bible)
        info = {
            "output": str(out_mp4),
            "width": cfg.format.width,
            "height": cfg.format.height,
            "fps": cfg.format.fps,
            "duration_ms": int(round(state.total_duration_s * 1000)),
            "size_bytes": out_mp4.stat().st_size,
            "reused_render": True,
        }
    else:
        info = film_renderer.render_film(
            state.scenes,
            style_id=state.style_id,
            style_bible=state.style_bible,
            out_mp4=out_mp4,
            work_dir=ctx.dir / "work",
            on_progress=lambda frac, detail: ctx.on_progress(0.2 + 0.75 * frac, detail),
        )
        fdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out_mp4, latest_mp4)
        info["reused_render"] = False

    state.status = "exported"
    state.latest_export_job_id = str(ctx.job.id)
    state.history.append({"revision": state.revision, "action": "export", "job_id": str(ctx.job.id)})
    film_mod.save_film(ctx.settings.data_dir, ctx.job.tenant_id, state)

    manifest = {
        "film_id": state.id,
        "title": state.title,
        "revision": state.revision,
        "style_id": state.style_id,
        "format": "mp4",
        "quality": ctx.options.get("quality", "high"),
        **info,
    }
    _write_json(ctx.dir / "export.json", manifest)
    _write_json(ctx.dir / "film.json", state.model_dump(mode="json"))
    _write_json(ctx.dir / "scenes.json", [s.model_dump(mode="json") for s in state.scenes])
    return {**manifest, "status": state.status, "usage": [meter.charge("renders", 1.0)]}


def run_film_thumbnails(ctx) -> dict[str, Any]:
    state = _load_owned_film(ctx)
    ctx.stage("thumbnails", 0.2, "designing 3 thumbnails (1280x720, <= 3 words)")

    explicit = ctx.options.get("concepts")
    if explicit:
        concepts = [FilmThumbnailConcept.model_validate(c) for c in explicit][:3]
    elif ctx.options.get("offline"):
        concepts = film_llm.fallback_thumbnail_concepts(state)
    else:
        concepts = film_llm.generate_thumbnail_concepts(ctx.settings, film=state)

    ctx.stage("thumbnails", 0.55, "rendering 1280x720 thumbnail PNGs")
    thumbs = film_renderer.render_thumbnails(state, concepts, ctx.dir)
    fdir = film_mod.film_dir(ctx.settings.data_dir, ctx.job.tenant_id, uuid.UUID(state.id))
    fdir.mkdir(parents=True, exist_ok=True)
    for item in thumbs:
        shutil.copy2(item["path"], fdir / item["file"])

    state.thumbnails = [{**item, "job_id": str(ctx.job.id)} for item in thumbs]
    film_mod.save_film(ctx.settings.data_dir, ctx.job.tenant_id, state)
    _write_json(ctx.dir / "film.json", state.model_dump(mode="json"))
    return {
        "film_id": state.id,
        "count": len(thumbs),
        "thumbnails": state.thumbnails,
        "usage": [meter.charge("images", float(len(thumbs)))],
    }


def run_film_titles(ctx) -> dict[str, Any]:
    state = _load_owned_film(ctx)
    ctx.stage("titles", 0.3, "generating 5 title options")
    titles = film_llm.generate_film_titles(ctx.settings, film=state)
    state.titles = titles
    film_mod.save_film(ctx.settings.data_dir, ctx.job.tenant_id, state)
    _write_json(ctx.dir / "titles.json", {"film_id": state.id, "titles": titles})
    return {
        "film_id": state.id,
        "count": len(titles),
        "titles": titles,
        "usage": [],
    }


def run_film_style_test(ctx) -> dict[str, Any]:
    raw_styles = ctx.options.get("styles") or list(DEFAULT_STYLE_TEST_STYLES)
    style_ids = [normalize_style_id(str(s)) for s in raw_styles]
    duration_s = float(ctx.options.get("duration_s", 10.0))
    title = str(ctx.options.get("title") or "STYLE TEST")
    ctx.stage("style_test", 0.05, f"rendering {len(style_ids)} styles side by side")
    info = film_renderer.render_style_comparison(
        style_ids,
        duration_s=duration_s,
        out_mp4=ctx.dir / "output.mp4",
        work_dir=ctx.dir / "work",
        style_bible=ctx.options.get("style_bible"),
        title=title,
        on_progress=lambda frac, detail: ctx.on_progress(0.05 + 0.9 * frac, detail),
    )
    return {**info, "usage": [meter.charge("renders", 1.0)]}


def run_film_shot_preview(ctx) -> dict[str, Any]:
    ctx.stage("shot_preview", 0.2, "rendering full-res reference test frame")
    shot_id = str(ctx.options.get("shot_id") or "shot_1")
    film_id = ctx.options.get("film_id")
    style_id = normalize_style_id(str(ctx.options.get("style_id") or "flat_design"))
    style_bible = ctx.options.get("style_bible") or StyleBibleConfig().model_dump(mode="json")
    cfg = StyleBibleConfig.model_validate(style_bible)
    expected_size = (cfg.format.width, cfg.format.height)

    scenes: list[FilmScene]
    existing_preview: Path | None = None
    if film_id:
        state = film_mod.load_film(ctx.settings.data_dir, ctx.job.tenant_id, uuid.UUID(str(film_id)))
        if state is None:
            raise RenderError(f"film {film_id} not found")
        scenes = state.scenes
        style_id = state.style_id
        style_bible = state.style_bible
        cfg = StyleBibleConfig.model_validate(style_bible)
        expected_size = (cfg.format.width, cfg.format.height)
        spec_sha = state.spec_digest()
        existing_preview = _existing_film_preview(ctx, state)
    else:
        raw_scene = ctx.options.get("scene")
        scenes = [FilmScene.model_validate(raw_scene)] if raw_scene else default_test_scenes(4.0)[:1]
        spec_sha = str(ctx.options.get("spec_sha256") or "")
        if not spec_sha:
            import hashlib

            spec_sha = hashlib.sha256(
                json.dumps(
                    {"shot_id": shot_id, "style_id": style_id, "scenes": [s.model_dump(mode="json") for s in scenes]},
                    sort_keys=True,
                ).encode()
            ).hexdigest()

    preview_override = ctx.options.get("preview_path")
    if preview_override and Path(str(preview_override)).is_file():
        existing_preview = Path(str(preview_override))

    scene_index = int(ctx.options.get("scene_index", 0))
    gate = shot_gate.prepare_reference_frame(
        ctx.settings.data_dir,
        ctx.job.tenant_id,
        shot_id=shot_id,
        spec_sha256=spec_sha,
        render_fn=lambda dest: Path(
            film_renderer.render_reference_frame(
                scenes,
                style_id=style_id,
                style_bible=style_bible,
                out_png=dest,
                scene_index=scene_index,
            )["path"]
        ),
        expected_size=expected_size,
        film_id=str(film_id) if film_id else None,
        existing_preview=existing_preview,
    )
    shutil.copy2(gate.frame_path, ctx.dir / "reference_frame.png")
    if film_id:
        state = film_mod.load_film(ctx.settings.data_dir, ctx.job.tenant_id, uuid.UUID(str(film_id)))
        if state is not None:
            state.frame_gate_id = gate.id
            film_mod.save_film(ctx.settings.data_dir, ctx.job.tenant_id, state)
    return {
        "frame_gate": shot_gate.gate_summary(gate),
        "reused_preview": gate.reused_preview,
        "usage": [],
    }


def run_film_shot_render(ctx) -> dict[str, Any]:
    ctx.stage("shot_render", 0.15, "checking reference-frame approval gate")
    gate_id = ctx.options.get("gate_id")
    skip_gate = bool(ctx.options.get("skip_frame_gate", False))
    shot_id = str(ctx.options.get("shot_id") or "shot_1")
    film_id = ctx.options.get("film_id")
    style_id = normalize_style_id(str(ctx.options.get("style_id") or "flat_design"))
    style_bible = ctx.options.get("style_bible") or StyleBibleConfig().model_dump(mode="json")

    if gate_id:
        gate = shot_gate.load_gate(ctx.settings.data_dir, ctx.job.tenant_id, uuid.UUID(str(gate_id)))
        if gate is None:
            raise RenderError("reference frame gate not found")
        if not skip_gate and gate.status != "approved":
            raise RenderError(f"reference frame {gate.id} is {gate.status}; approve before full render")
        shot_id = gate.shot_id
        film_id = gate.film_id or film_id

    if film_id:
        state = film_mod.load_film(ctx.settings.data_dir, ctx.job.tenant_id, uuid.UUID(str(film_id)))
        if state is None:
            raise RenderError(f"film {film_id} not found")
        scenes = state.scenes
        style_id = state.style_id
        style_bible = state.style_bible
        spec_sha = state.spec_digest()
    else:
        raw_scene = ctx.options.get("scene")
        scenes = [FilmScene.model_validate(raw_scene)] if raw_scene else default_test_scenes(4.0)[:1]
        spec_sha = str(ctx.options.get("spec_sha256") or "")

    if not gate_id and not skip_gate:
        try:
            shot_gate.require_approved_or_skip(
                ctx.settings.data_dir,
                ctx.job.tenant_id,
                shot_id=shot_id,
                spec_sha256=spec_sha,
                film_id=str(film_id) if film_id else None,
                skip_frame_gate=False,
            )
        except shot_gate.FrameGateError as exc:
            raise RenderError(str(exc)) from exc

    ctx.stage("shot_render", 0.3, "rendering full shot")
    info = film_renderer.render_film(
        scenes,
        style_id=style_id,
        style_bible=style_bible,
        out_mp4=ctx.dir / "output.mp4",
        work_dir=ctx.dir / "work",
        on_progress=lambda frac, detail: ctx.on_progress(0.3 + 0.65 * frac, detail),
    )
    return {
        "shot_id": shot_id,
        "film_id": film_id,
        "gate_id": gate_id,
        "gate_status": "skipped" if skip_gate else "approved",
        **info,
        "usage": [meter.charge("renders", 1.0)],
    }


FILM_RUNNERS = {
    "film_ideas": run_film_ideas,
    "film_plan": run_film_plan,
    "film_render": run_film_render,
    "film_fix": run_film_fix,
    "film_export": run_film_export,
    "film_thumbnails": run_film_thumbnails,
    "film_titles": run_film_titles,
    "film_style_test": run_film_style_test,
    "film_shot_preview": run_film_shot_preview,
    "film_shot_render": run_film_shot_render,
}
