"""Generic Motion Engine API: discover engines/templates, validate specs, analyze beats, and queue async renders.

Routes (all require Bearer API key auth):
- GET  /v1/motion/engines
- GET  /v1/motion/engines/{name}/templates
- POST /v1/motion/validate
- POST /v1/motion/renders        (202 async job on existing worker; tenant-scoped; quota like creative renders)
- POST /v1/motion/beats/analyze  (multipart audio upload -> librosa beat/tempo/onset/section analysis)
"""

from __future__ import annotations

import hashlib
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, File, Header, HTTPException, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from video_studio.api import DbSession, JobOut, TenantId
from video_studio.asset_library import library_dir
from video_studio.db import Job, JobStatus, Tenant, Upload, UploadStatus, session_scope, utcnow
from video_studio.ingest import source_path
from video_studio.motion.base import MotionSpecError
from video_studio.motion.registry import get_engine, list_engines
from video_studio.objectstore import from_settings, object_key, upload_key
from video_studio.pipeline import Cancelled
from video_studio.providers import netguard
from video_studio.providers.base import ProviderError
from video_studio.render import RenderError
from video_studio.storage import DOWNLOADABLE, job_dir
from video_studio.studio import usage as meter
from video_studio.studio_api import _replay, queue
from video_studio.usage import MOTION_RENDER_KIND, plan_for

if TYPE_CHECKING:
    from video_studio.studio.jobs import Context

router = APIRouter(prefix="/v1/motion")

MAX_ANALYZE_BYTES = 100 * 1024 * 1024
DEFAULT_RESERVE_SECONDS = 60
MotionIdempotencyKey = Annotated[
    str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[!-~]+$")
]


class MotionEngineOut(BaseModel):
    name: str
    summary: str
    license: str
    available: bool
    reason: str


class MotionTemplateOut(BaseModel):
    id: str
    summary: str
    params: dict[str, Any]


class MotionValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str = Field(min_length=1, max_length=64)
    spec: dict[str, Any]


class MotionValidateResponse(BaseModel):
    valid: bool
    engine: str
    errors: list[dict[str, str]]


class MotionRenderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str = Field(min_length=1, max_length=64)
    spec: dict[str, Any]


def _get_engine_or_404(name: str):
    try:
        return get_engine(name)
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown motion engine: {name}") from None


def _check_media_ref(db: Session, tenant_id: uuid.UUID, ref: str, field_name: str, data_dir: Path) -> None:
    """Ensure a server-submitted media reference is tenant-owned (`upload:<uuid>` / `asset:<name>`) or public HTTPS.

    Raw local filesystem paths are never accepted over HTTP to preserve tenant and host isolation.
    """
    if ref.startswith("upload:"):
        raw_id = ref.removeprefix("upload:").strip()
        try:
            uid = uuid.UUID(raw_id)
        except ValueError:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"{field_name}: invalid upload UUID") from None
        upload = db.scalar(
            select(Upload).where(
                Upload.id == uid,
                Upload.tenant_id == tenant_id,
                Upload.status == UploadStatus.READY,
                Upload.deleted_at.is_(None),
            )
        )
        if upload is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"{field_name}: upload not found or not ready")
        return

    if ref.startswith("asset:"):
        name = ref.removeprefix("asset:").strip()
        if not name or "/" in name or "\\" in name or name in {".", ".."} or Path(name).name != name:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"{field_name}: invalid asset name")
        root = library_dir(data_dir, tenant_id).resolve()
        candidate = (root / name).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"{field_name}: asset not found")
        return

    if ref.startswith("https://"):
        try:
            netguard.require_public_https(ref)
        except ProviderError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"{field_name}: {exc}") from None
        return

    raise HTTPException(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        f"{field_name}: must be an upload:<uuid>, asset:<name>, or public https:// URL",
    )


def _validate_remote_refs(db: Session, tenant_id: uuid.UUID, spec: dict[str, Any], data_dir: Path) -> None:
    audio = spec.get("audio")
    if isinstance(audio, str) and audio.strip():
        _check_media_ref(db, tenant_id, audio.strip(), "spec.audio", data_dir)
    clips = spec.get("clips")
    if isinstance(clips, list):
        for i, clip in enumerate(clips):
            if isinstance(clip, str) and clip.strip():
                _check_media_ref(db, tenant_id, clip.strip(), f"spec.clips[{i}]", data_dir)


def _resolve_worker_ref(
    db: Session,
    tenant_id: uuid.UUID,
    ref: str,
    settings,
    workdir: Path,
) -> str:
    """Resolve `upload:<uuid>` or `asset:<name>` into a verified tenant-owned local file path for the engine."""
    if ref.startswith("upload:"):
        uid = uuid.UUID(ref.removeprefix("upload:").strip())
        upload = db.scalar(
            select(Upload).where(
                Upload.id == uid,
                Upload.tenant_id == tenant_id,
                Upload.status == UploadStatus.READY,
                Upload.deleted_at.is_(None),
            )
        )
        if upload is None:
            raise RenderError("motion render upload is no longer available")
        path = source_path(settings.data_dir, tenant_id, uid)
        if not path.exists() and settings.storage_backend == "s3":
            dest = workdir / f"upload_{uid}{Path(upload.filename).suffix.lower() or '.bin'}"
            from_settings(settings).get_file(upload_key(tenant_id, uid), dest)
            return str(dest)
        if not path.is_file():
            raise RenderError("motion render upload file is missing")
        return str(path)

    if ref.startswith("asset:"):
        name = ref.removeprefix("asset:").strip()
        if not name or "/" in name or "\\" in name or name in {".", ".."} or Path(name).name != name:
            raise RenderError("invalid motion render asset reference")
        root = library_dir(settings.data_dir, tenant_id).resolve()
        candidate = (root / name).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            raise RenderError("motion render asset is no longer available")
        return str(candidate)

    if ref.startswith("https://"):
        try:
            netguard.require_public_https(ref)
        except ProviderError as exc:
            raise RenderError(str(exc)) from None
        return ref

    raise RenderError("unsupported media reference in motion render spec")


def _resolve_worker_spec(db: Session, tenant_id: uuid.UUID, spec: dict[str, Any], settings, workdir: Path) -> dict:
    resolved = dict(spec)
    audio = resolved.get("audio")
    if isinstance(audio, str) and audio.strip():
        resolved["audio"] = _resolve_worker_ref(db, tenant_id, audio.strip(), settings, workdir)
    clips = resolved.get("clips")
    if isinstance(clips, list):
        resolved["clips"] = [
            _resolve_worker_ref(db, tenant_id, c.strip(), settings, workdir) if isinstance(c, str) else c for c in clips
        ]
    return resolved


@router.get("/engines", response_model=list[MotionEngineOut])
def get_motion_engines(_tenant: TenantId) -> list[MotionEngineOut]:
    return [MotionEngineOut(**row) for row in list_engines()]


@router.get("/engines/{name}/templates", response_model=list[MotionTemplateOut])
def get_motion_templates(name: str, _tenant: TenantId) -> list[MotionTemplateOut]:
    engine = _get_engine_or_404(name)
    return [MotionTemplateOut(**tpl) for tpl in engine.templates()]


@router.post("/validate", response_model=MotionValidateResponse)
def validate_motion_spec(body: MotionValidateRequest, _tenant: TenantId) -> MotionValidateResponse:
    engine = _get_engine_or_404(body.engine)
    try:
        engine.validate(body.spec)
    except MotionSpecError as exc:
        return MotionValidateResponse(valid=False, engine=engine.name, errors=exc.errors)
    return MotionValidateResponse(valid=True, engine=engine.name, errors=[])


@router.post("/renders", status_code=status.HTTP_202_ACCEPTED, response_model=JobOut)
def submit_motion_render(
    tenant_id: TenantId,
    db: DbSession,
    body: MotionRenderRequest,
    idempotency_key: MotionIdempotencyKey = None,
) -> JobOut:
    from video_studio.config import get_settings

    engine = _get_engine_or_404(body.engine)
    ok, reason = engine.available()
    if not ok:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, reason or f"motion engine {body.engine!r} unavailable")
    try:
        engine.validate(body.spec)
    except MotionSpecError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None

    options = {"engine": engine.name, "spec": body.spec}
    replay = _replay(db, tenant_id, MOTION_RENDER_KIND, options, idempotency_key)
    if replay is not None:
        return replay

    settings = get_settings()
    _validate_remote_refs(db, tenant_id, body.spec, settings.data_dir)

    plan = plan_for(db.get_one(Tenant, tenant_id))
    max_ms = plan.max_video_seconds * 1000
    raw_duration = body.spec.get("duration_s")
    if isinstance(raw_duration, int | float) and not isinstance(raw_duration, bool):
        reserved_ms = max(1, round(float(raw_duration) * 1000))
    else:
        reserved_ms = min(plan.max_video_seconds, DEFAULT_RESERVE_SECONDS) * 1000
    if reserved_ms > max_ms:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"render exceeds the workspace duration limit of {plan.max_video_seconds} seconds",
        )

    template = str(body.spec.get("template") or "render")
    return queue(
        db,
        tenant_id,
        MOTION_RENDER_KIND,
        f"Motion {engine.name}:{template}",
        options,
        idempotency_key,
        reserved_render_ms=reserved_ms,
    )


@router.post("/beats/analyze")
async def analyze_beats(
    _tenant: TenantId,
    file: Annotated[UploadFile, File(description="Audio file (mp3, wav, m4a, flac, ogg) to analyze for beats")],
) -> dict[str, Any]:
    from video_studio.motion.engines.beats import analyze_audio

    engine = _get_engine_or_404("beats")
    ok, reason = engine.available()
    if not ok:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, reason)

    suffix = Path(file.filename or "audio.wav").suffix.lower()
    if not suffix or len(suffix) > 8:
        suffix = ".bin"
    with tempfile.TemporaryDirectory(prefix="vs-api-beats-") as tmpdir:
        dest = Path(tmpdir) / f"input{suffix}"
        total = 0
        with dest.open("wb") as handle:
            while chunk := await file.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_ANALYZE_BYTES:
                    raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "audio file exceeds the 100 MiB limit")
                handle.write(chunk)
        if total == 0:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "audio file is empty")
        try:
            return analyze_audio(dest)
        except Exception as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"could not analyze audio: {exc}") from None


def run_motion_job(ctx: Context) -> dict[str, Any]:
    """Execute a queued `studio_motion_render` job on the fenced worker and publish output.mp4."""
    ctx.stage("validate", 0.05, "validating motion spec")
    engine_name = str(ctx.options.get("engine") or "")
    spec = ctx.options.get("spec")
    if not engine_name or not isinstance(spec, dict):
        raise RenderError("invalid motion render job payload")

    try:
        engine = get_engine(engine_name)
    except KeyError as exc:
        raise RenderError(str(exc)) from exc

    ok, reason = engine.available()
    if not ok:
        raise RenderError(reason or f"motion engine {engine_name!r} is unavailable")
    try:
        engine.validate(spec)
    except MotionSpecError as exc:
        raise RenderError(str(exc)) from exc

    file_name = "output.mp4"
    output = ctx.dir / file_name
    work = ctx.dir / "work"
    work.mkdir(parents=True, exist_ok=True)

    with session_scope() as db:
        resolved_spec = _resolve_worker_spec(db, ctx.job.tenant_id, spec, ctx.settings, work)

    ctx.stage("render", 0.2, f"rendering with {engine.name}")
    try:
        rendered = engine.render(resolved_spec, output)
    except (MotionSpecError, ValueError, RuntimeError, FileNotFoundError) as exc:
        raise RenderError(str(exc)) from exc

    duration_ms = max(1, round(rendered.duration_s * 1000))
    if ctx.max_output_ms and duration_ms > ctx.max_output_ms:
        raise RenderError("motion render exceeded the workspace duration limit")

    ctx.stage("publish", 0.95, "saving rendered output")
    with output.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    charges = [meter.charge("renders", 1)]
    result: dict[str, Any] = {
        "kind": MOTION_RENDER_KIND,
        "engine": engine.name,
        "file": file_name,
        "sha256": digest,
        "width": rendered.width,
        "height": rendered.height,
        "fps": rendered.fps,
        "duration_ms": duration_ms,
        "quota_duration_ms": duration_ms,
        "size_bytes": output.stat().st_size,
        "meta": rendered.meta,
        "charged": charges,
    }
    try:
        with session_scope() as db:
            job = db.scalar(
                select(Job).where(Job.id == ctx.job.id, Job.tenant_id == ctx.job.tenant_id).with_for_update()
            )
            if (
                job is None
                or job.status != JobStatus.RUNNING
                or job.attempts != ctx.job.attempts
                or job.cancel_requested
            ):
                raise Cancelled("publish")
            destination = job_dir(ctx.settings.data_dir, job.tenant_id, job.id) / file_name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if ctx.settings.storage_backend == "s3":
                try:
                    from_settings(ctx.settings).put_file(
                        object_key(job.tenant_id, job.id, file_name), output, DOWNLOADABLE[file_name]
                    )
                except Exception as exc:
                    raise OSError("motion render storage is unavailable") from exc
            output.replace(destination)
            meter.record(db, job.tenant_id, charges, job.id, None)
            job.status, job.result, job.finished_at = JobStatus.SUCCEEDED, result, utcnow()
            job.progress, job.stage, job.detail, job.error = 1.0, None, "done", None
    except SQLAlchemyError as exc:
        raise OSError("motion render could not be committed") from exc
    return result
