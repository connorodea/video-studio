"""Authenticated HTTP API and worker execution for headless Blender 3D cinematic loops.

Routes (all require tenant auth via `TenantId` and enforce strict 404 cross-tenant isolation):
  GET  /v1/blender/status                    Headless Blender availability, version, compute policy & limits
  POST /v1/blender/check                     Pre-flight ShotSpec validation, license check, AST check & loop math
  POST /v1/blender/shots                     Queue an async Blender 3D loop job (202 JobOut, Idempotency-Key)
  GET  /v1/blender/shots                     List this tenant's Blender 3D shot jobs, newest first
  GET  /v1/blender/shots/{job_id}            Inspect one shot job, seam/movie QA, credits & signed file links
  GET  /v1/blender/shots/{job_id}/check      Read verify.json (seam diff + ffprobe movie QA) for a succeeded shot
  GET  /v1/blender/shots/{job_id}/files/{fn} Download output.mp4, breakdown.mp4, scene.blend, credits.json, etc.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Header, HTTPException, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from video_studio import colab_compute
from video_studio.api import DbSession, JobOut, TenantId
from video_studio.blender3d import (
    BlenderRenderError,
    BlenderUnavailableError,
    ComputeTarget,
    ShotSpec,
    UnsafeBpyCodeError,
    blender_status,
    build_loop_frame_plan,
    generate_scene_script,
    render_blender_shot,
)
from video_studio.compute_quota import ComputeConcurrencyExceeded, acquire_cpu_slot
from video_studio.config import Settings, get_settings
from video_studio.db import TERMINAL, Job, JobStatus, Tenant, session_scope
from video_studio.observability import audit
from video_studio.render import RenderError
from video_studio.spend import cpu_ops_limit
from video_studio.storage import SigningError, available_downloads, check_writable, job_dir, sign

if TYPE_CHECKING:
    from video_studio.studio.jobs import Context

log = logging.getLogger(__name__)
router = APIRouter()

BLENDER_SHOT_KIND = "blender_3d"
ALLOWED_BLENDER_FILES: frozenset[str] = frozenset(
    {
        "output.mp4",
        "breakdown.mp4",
        "scene.blend",
        "render_settings.json",
        "credits.json",
        "verify.json",
        "seam_start.png",
        "seam_end.png",
        "manifest.json",
        "scene_render.py",
    }
)


# ---------- request / response schemas ----------


class BlenderShotCreate(ShotSpec):
    """POST /v1/blender/shots body: full ShotSpec plus optional compute backend selector."""

    remote: ComputeTarget | None = Field(
        default=None,
        description="Compute target: 'local' (default) or 'colab' (owner-only Colab GPU, requires VS_COLAB_ENABLED).",
    )


class BlenderCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec: ShotSpec
    remote: ComputeTarget | None = None


class BlenderShotJobOut(JobOut):
    shot: dict[str, Any] | None = None
    plan: dict[str, Any] | None = None
    verify: dict[str, Any] | None = None
    credits: dict[str, Any] | None = None
    render_settings: dict[str, Any] | None = None
    files: dict[str, str] | None = None


# ---------- helpers ----------


def _plan_frame_cap(settings: Settings, plan_name: str) -> int:
    caps = {
        "free": settings.blender_max_frames_free,
        "creator": settings.blender_max_frames_pro,
        "pro": settings.blender_max_frames_pro,
        "business": settings.blender_max_frames_business,
        "self_hosted": settings.blender_max_frames_business,
    }
    return int(caps.get(plan_name, settings.blender_max_frames_free))


def _tenant_plan_name(db: DbSession, tenant_id: uuid.UUID) -> str:
    tenant = db.get(Tenant, tenant_id)
    return tenant.plan if tenant is not None else "free"


def _tenant_cpu_limit(settings: Settings, tenant_id: uuid.UUID) -> int:
    plan_name = "free"
    try:
        with session_scope() as db:
            tenant = db.get(Tenant, tenant_id)
            if tenant is not None:
                plan_name = tenant.plan
    except Exception:
        plan_name = "free"
    return cpu_ops_limit(settings, plan_name)


def _owned_blender_job(db: DbSession, tenant_id: uuid.UUID, job_id: uuid.UUID) -> Job:
    job = db.scalar(
        select(Job).where(
            Job.id == job_id,
            Job.tenant_id == tenant_id,
            Job.kind == BLENDER_SHOT_KIND,
            Job.purged_at.is_(None),
        )
    )
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "blender shot job not found")
    return job


def _read_json_artifact(
    settings: Settings,
    tenant_id: uuid.UUID,
    job_id: uuid.UUID,
    name: str,
) -> dict[str, Any] | None:
    path = job_dir(settings.data_dir, tenant_id, job_id) / name
    if not path.is_file() or path.is_symlink():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _signed_files(job: Job, settings: Settings) -> dict[str, str] | None:
    if job.status != JobStatus.SUCCEEDED or job.purged_at is not None:
        return None
    directory = job_dir(settings.data_dir, job.tenant_id, job.id)
    names = [name for name in available_downloads(directory, only_existing=True) if name in ALLOWED_BLENDER_FILES]
    if not names:
        return {}
    if settings.storage_backend == "s3":
        from video_studio.objectstore import from_settings, object_key

        store = from_settings(settings)
        return {
            name: store.presigned_get(object_key(job.tenant_id, job.id, name), settings.signed_url_ttl_s, name)
            for name in names
        }
    try:
        base = settings.public_base_url.rstrip("/")
        return {
            name: (
                f"{base}/v1/media/"
                f"{sign(settings.signing_secret, job.tenant_id, job.id, name, settings.signed_url_ttl_s)}"
            )
            for name in names
        }
    except SigningError:
        return {name: f"/v1/blender/shots/{job.id}/files/{name}" for name in names}


def _shot_job_out(job: Job, settings: Settings) -> BlenderShotJobOut:
    base = JobOut.model_validate(job, from_attributes=True).model_dump()
    result = job.result if isinstance(job.result, dict) else {}
    opts = job.options if isinstance(job.options, dict) else {}
    shot_meta = result.get("blender") if isinstance(result.get("blender"), dict) else opts.get("shot_spec")
    plan_meta = result.get("plan") if isinstance(result.get("plan"), dict) else opts.get("plan")
    verify_payload = (
        _read_json_artifact(settings, job.tenant_id, job.id, "verify.json")
        if job.status == JobStatus.SUCCEEDED
        else None
    )
    credits_payload = _read_json_artifact(settings, job.tenant_id, job.id, "credits.json")
    render_settings_payload = _read_json_artifact(settings, job.tenant_id, job.id, "render_settings.json")
    return BlenderShotJobOut(
        **base,
        shot=shot_meta if isinstance(shot_meta, dict) else None,
        plan=plan_meta if isinstance(plan_meta, dict) else None,
        verify=verify_payload,
        credits=credits_payload,
        render_settings=render_settings_payload,
        files=_signed_files(job, settings),
    )


def _enforce_remote_gate(settings: Settings, tenant_id: uuid.UUID, remote: ComputeTarget) -> None:
    if remote != "colab":
        return
    try:
        colab_compute.check_colab_access(settings, tenant_id)
    except colab_compute.ColabDisabledError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except colab_compute.ColabForbiddenError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc


# ---------- worker entry point (called via video_studio.studio.jobs.RUNNERS["blender_3d"]) ----------


def run_blender_shot_context(ctx: Context) -> dict[str, Any]:
    """Execute one claimed `blender_3d` shot job through the shared `studio.jobs` runner registry."""
    opts = ctx.options
    raw_spec = opts.get("shot_spec")
    if not isinstance(raw_spec, dict):
        raise RenderError("blender_3d job is missing shot_spec")

    try:
        spec = ShotSpec.model_validate(raw_spec)
    except (ValidationError, UnsafeBpyCodeError) as exc:
        raise RenderError(f"invalid blender shot spec: {exc}") from exc

    remote: ComputeTarget = str(opts.get("remote") or ctx.settings.blender_remote or "local")  # type: ignore[assignment]
    out_dir = ctx.dir
    out_dir.mkdir(parents=True, exist_ok=True)

    if remote == "colab":
        ctx.stage("colab_dispatch", 0.10, "submitting Blender script to owner-only Colab GPU")
        script_src = generate_scene_script(spec)
        width, height = spec.target_resolution()
        plan = build_loop_frame_plan(
            duration_s=spec.duration_s,
            fps=spec.fps,
            start_frame=spec.start_frame,
            loop=spec.loop,
            shutter_handles=spec.shutter_handles,
        )
        try:
            with session_scope() as db:
                row = colab_compute.run_colab_job(
                    db,
                    ctx.job.tenant_id,
                    kind="blender_cycles",
                    model_id="blender-cycles-optix",
                    width=width,
                    height=height,
                    samples=spec.resolved_samples(),
                    frames=len(plan.render_frame_numbers),
                    checkpoints=True,
                    blender_script=script_src,
                    settings=ctx.settings,
                )
                colab_data = colab_compute.job_to_dict(row)
                db.commit()
        except Exception as exc:
            raise RenderError(f"colab blender dispatch failed: {exc}") from exc

        (out_dir / "credits.json").write_text(json.dumps(spec.credits_manifest(), indent=2), encoding="utf-8")
        (out_dir / "render_settings.json").write_text(
            json.dumps(
                {
                    "remote": "colab",
                    "colab_job_id": colab_data.get("id"),
                    "width": width,
                    "height": height,
                    "samples": spec.resolved_samples(),
                    "plan": plan.to_dict(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return {
            "kind": BLENDER_SHOT_KIND,
            "remote_mode": "colab",
            "colab_job": colab_data,
            "plan": plan.to_dict(),
            "files": ["credits.json", "render_settings.json"],
            "duration_ms": int(round(plan.duration_s * 1000)),
            "usage": [],
        }

    cpu_limit = _tenant_cpu_limit(ctx.settings, ctx.job.tenant_id)
    stage_progress = {
        "prepare": 0.08,
        "render_final": 0.25,
        "verify_blend": 0.55,
        "seam_check": 0.65,
        "encode": 0.72,
        "movie_check": 0.80,
        "render_breakdown": 0.88,
    }

    def _on_stage(stage: str) -> None:
        ctx.stage(stage, stage_progress.get(stage, 0.5), f"blender3d:{stage}")

    try:
        with acquire_cpu_slot(
            ctx.job.tenant_id,
            cpu_limit,
            lease_ttl_s=float(ctx.settings.render_timeout_s) + 60.0,
            operation="blender3d.shot",
        ):
            res = render_blender_shot(
                spec,
                out_dir,
                settings=ctx.settings,
                on_stage=_on_stage,
            )
    except ComputeConcurrencyExceeded as exc:
        raise RenderError(f"CPU compute concurrency limit reached: {exc}") from exc
    except (BlenderUnavailableError, BlenderRenderError) as exc:
        raise RenderError(str(exc)[:2000]) from exc

    summary = res.to_dict()
    return {
        "kind": BLENDER_SHOT_KIND,
        "remote_mode": "local",
        "files": sorted(summary["files"].keys()),
        "duration_ms": int(round(res.plan.duration_s * 1000)),
        "plan": res.plan.to_dict(),
        "blender": res.blender_summary,
        "seam_check": res.seam_check.to_dict() if res.seam_check else None,
        "movie_check": res.movie_check.to_dict(),
        "breakdown_movie_check": res.breakdown_movie_check.to_dict() if res.breakdown_movie_check else None,
        "reopen_verified": res.reopen_verified,
        "usage": [],
    }


# ---------- HTTP routes ----------


@router.get("/v1/blender/status")
def get_blender_status(tenant_id: TenantId, db: DbSession) -> dict[str, Any]:
    """Report headless Blender availability, version, compute backend mode, and this tenant's frame cap."""
    settings = get_settings()
    plan_name = _tenant_plan_name(db, tenant_id)
    info = blender_status(settings)
    info["plan"] = plan_name
    info["max_frames"] = _plan_frame_cap(settings, plan_name)
    return info


@router.post("/v1/blender/check")
def check_blender_spec(body: BlenderCheckRequest, tenant_id: TenantId, db: DbSession) -> dict[str, Any]:
    """Pre-flight validate a ShotSpec, asset licenses, custom bpy safety, loop math, and plan limits."""
    settings = get_settings()
    spec = body.spec
    remote: ComputeTarget = body.remote or settings.blender_remote
    _enforce_remote_gate(settings, tenant_id, remote)

    plan = build_loop_frame_plan(
        duration_s=spec.duration_s,
        fps=spec.fps,
        start_frame=spec.start_frame,
        loop=spec.loop,
        shutter_handles=spec.shutter_handles,
    )
    plan_name = _tenant_plan_name(db, tenant_id)
    max_frames = _plan_frame_cap(settings, plan_name)
    warnings: list[str] = []
    if plan.cycle_frames > max_frames:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"shot requires {plan.cycle_frames} frames, exceeding plan '{plan_name}' limit of {max_frames} frames",
        )
    # Verify script generation succeeds cleanly.
    generate_scene_script(spec)
    width, height = spec.target_resolution()
    if spec.quality == "final" and not spec.breakdown:
        warnings.append("Tip: run a quality='proxy' timing proof before final Cycles renders.")
    return {
        "ok": True,
        "remote": remote,
        "resolution": [width, height],
        "engine_preference": spec.resolved_engine_preference(),
        "samples": spec.resolved_samples(),
        "plan": plan.to_dict(),
        "credits": spec.credits_manifest(),
        "warnings": warnings,
    }


@router.post("/v1/blender/shots", status_code=status.HTTP_202_ACCEPTED, response_model=JobOut)
def create_blender_shot(
    body: BlenderShotCreate,
    tenant_id: TenantId,
    db: DbSession,
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=128, pattern=r"\S")] = None,
) -> JobOut:
    """Queue an asynchronous headless Blender 3D cinematic loop render job."""
    from video_studio.studio_api import queue

    settings = get_settings()
    try:
        check_writable(settings.data_dir)
    except OSError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "storage unavailable", headers={"Retry-After": "30"}
        ) from exc

    remote: ComputeTarget = body.remote or settings.blender_remote
    _enforce_remote_gate(settings, tenant_id, remote)

    spec_data = body.model_dump(mode="json", exclude={"remote"})
    spec = ShotSpec.model_validate(spec_data)
    plan = build_loop_frame_plan(
        duration_s=spec.duration_s,
        fps=spec.fps,
        start_frame=spec.start_frame,
        loop=spec.loop,
        shutter_handles=spec.shutter_handles,
    )

    plan_name = _tenant_plan_name(db, tenant_id)
    max_frames = _plan_frame_cap(settings, plan_name)
    if plan.cycle_frames > max_frames:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"shot requires {plan.cycle_frames} frames, exceeding plan '{plan_name}' limit of {max_frames} frames",
        )

    options: dict[str, Any] = {
        "shot_spec": spec_data,
        "plan": plan.to_dict(),
        "remote": remote,
    }
    topic = f"blender3d:{spec.subject[:120]}"
    out = queue(
        db,
        tenant_id,
        kind=BLENDER_SHOT_KIND,
        topic=topic,
        options=options,
        idempotency_key=idempotency_key,
    )
    audit(
        "blender.shot_queued",
        job_id=str(out.id),
        quality=spec.quality,
        aspect=spec.aspect,
        frames=plan.cycle_frames,
        breakdown=spec.breakdown,
        remote=remote,
    )
    return out


@router.get("/v1/blender/shots", response_model=list[JobOut])
def list_blender_shots(
    tenant_id: TenantId,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    before: datetime | None = None,
) -> list[JobOut]:
    """List this tenant's Blender 3D shot jobs, newest first."""
    stmt = select(Job).where(
        Job.tenant_id == tenant_id,
        Job.kind == BLENDER_SHOT_KIND,
        Job.purged_at.is_(None),
    )
    if before is not None:
        stmt = stmt.where(Job.created_at < before)
    rows = db.scalars(stmt.order_by(Job.created_at.desc()).limit(limit)).all()
    return [JobOut.model_validate(row, from_attributes=True) for row in rows]


@router.get("/v1/blender/shots/{job_id}", response_model=BlenderShotJobOut)
def get_blender_shot(
    job_id: uuid.UUID,
    tenant_id: TenantId,
    db: DbSession,
    wait_s: Annotated[int, Query(ge=0, le=30)] = 0,
) -> BlenderShotJobOut:
    """Inspect one tenant-owned Blender 3D shot job with seam/movie QA, credits, and download links."""
    job = _owned_blender_job(db, tenant_id, job_id)
    if wait_s > 0 and job.status not in TERMINAL:
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            time.sleep(0.25)
            db.expire_all()
            job = _owned_blender_job(db, tenant_id, job_id)
            if job.status in TERMINAL:
                break
    return _shot_job_out(job, get_settings())


@router.get("/v1/blender/shots/{job_id}/check")
def get_blender_shot_check(
    job_id: uuid.UUID,
    tenant_id: TenantId,
    db: DbSession,
) -> dict[str, Any]:
    """Return verify.json (seam diff + ffprobe movie QA) for a succeeded tenant-owned Blender shot."""
    job = _owned_blender_job(db, tenant_id, job_id)
    if job.status != JobStatus.SUCCEEDED:
        raise HTTPException(status.HTTP_409_CONFLICT, "blender shot job has not succeeded")
    payload = _read_json_artifact(get_settings(), tenant_id, job_id, "verify.json")
    if payload is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "verify.json not found")
    return payload


@router.get("/v1/blender/shots/{job_id}/files/{filename}")
def download_blender_shot_file(
    job_id: uuid.UUID,
    filename: str,
    tenant_id: TenantId,
    db: DbSession,
) -> FileResponse:
    """Download an output artifact from a succeeded tenant-owned Blender 3D shot job."""
    if Path(filename).name != filename or filename not in ALLOWED_BLENDER_FILES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    job = _owned_blender_job(db, tenant_id, job_id)
    if job.status != JobStatus.SUCCEEDED:
        raise HTTPException(status.HTTP_409_CONFLICT, "blender shot job has not succeeded")
    settings = get_settings()
    base = job_dir(settings.data_dir, tenant_id, job_id).resolve()
    path = base / filename
    if path.is_symlink() or not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    resolved = path.resolve()
    if not resolved.is_relative_to(base):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return FileResponse(resolved, media_type=media_type, filename=filename)
