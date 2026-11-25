"""The agent video-editing API (docs/AGENT_API.md): projects made of media, transcripts, text-based edits, and the jobs
that render them. Everything is tenant-scoped through the API key, long work is a job (GET /v1/jobs/{id}, with
`wait_s` to hold the request, and POST /v1/jobs/{id}/cancel), and the agent's tools call the functions below.

  media     POST /v1/studio/media (multipart)  POST /v1/studio/media/import (from a URL)   + /v1/uploads (resumable)
  projects  GET/POST /v1/studio/projects  GET/PATCH/DELETE /v1/studio/projects/{id}  GET /v1/studio/folders
  words     POST .../transcribe  GET .../transcript?format=json|txt|srt|vtt&edited=
  edits     POST .../edits  GET .../edits  POST .../edits/undo  POST .../instructions (the agent edits for you)
  output    POST .../render  POST .../clips  POST .../cleanup  POST .../revoice  GET .../timeline?format=otio|fcpxml|edl
  video     POST /v1/studio/animations (a topic made into an animated video)
  account   GET /v1/studio/usage  GET /v1/studio/capabilities
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, File, Form, Header, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import String, and_, cast, func, or_, select, update
from sqlalchemy.orm import Session

from video_studio import edit_ops as eo
from video_studio.api import DbSession, JobOut, TenantId, _out
from video_studio.config import get_settings
from video_studio.db import (
    ClipWorkflow,
    Job,
    JobStatus,
    StudioEdit,
    StudioProject,
    Tenant,
    Upload,
    UploadStatus,
    session_scope,
    utcnow,
)
from video_studio.observability import audit
from video_studio.studio import textedit
from video_studio.studio import transcript as tr
from video_studio.studio import usage as meter
from video_studio.studio.jobs import WHISPER_MODELS

router = APIRouter()
FOLDER_RE = re.compile(r"^/([A-Za-z0-9 _.\-]{1,60}(/[A-Za-z0-9 _.\-]{1,60}){0,5})?$")
MULTIPART_MAX_BYTES = 512 * 1024 * 1024
EXPORT_TYPES = {"otio": "application/json", "fcpxml": "application/xml", "edl": "text/plain; charset=utf-8"}


def clean_folder(value: str) -> str:
    folder = "/" + "/".join(p for p in value.strip().split("/") if p)
    if not FOLDER_RE.fullmatch(folder) or ".." in folder.split("/"):
        raise ValueError("a folder looks like /interviews/2026: up to 6 levels of letters, digits, spaces, _ . -")
    return folder


Folder = Annotated[str, Field(max_length=200)]


class ProjectOut(BaseModel):
    id: uuid.UUID
    name: str
    folder: str
    kind: Literal["media", "animated"]
    status: Literal["needs_transcript", "ready"]
    duration_ms: int | None
    edited_duration_ms: int | None
    words: int
    active_edits: int
    upload_id: uuid.UUID | None
    source_job_id: uuid.UUID | None
    tts_voice: str | None
    created_at: datetime
    updated_at: datetime


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    upload_id: uuid.UUID | None = Field(default=None, description="a ready upload (POST /v1/uploads)")
    job_id: uuid.UUID | None = Field(default=None, description="a succeeded video job to edit further")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    folder: Folder = "/"

    @field_validator("folder")
    @classmethod
    def _folder(cls, v: str) -> str:
        return clean_folder(v)


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    folder: Folder | None = None

    @field_validator("folder")
    @classmethod
    def _folder(cls, v: str | None) -> str | None:
        return clean_folder(v) if v is not None else None


def _out_project(db: Session, p: StudioProject) -> ProjectOut:
    words = len((p.transcript or {}).get("words", []))
    active = db.scalar(
        select(func.count())
        .select_from(StudioEdit)
        .where(StudioEdit.project_id == p.id, StudioEdit.undone_at.is_(None))
    )
    return ProjectOut(
        id=p.id,
        name=p.name,
        folder=p.folder,
        kind=p.kind,
        status="ready" if p.transcript else "needs_transcript",
        duration_ms=p.duration_ms,
        edited_duration_ms=(p.edl or {}).get("duration_ms", p.duration_ms),
        words=words,
        active_edits=active or 0,
        upload_id=p.upload_id,
        source_job_id=p.source_job_id,
        tts_voice=p.tts_voice,
        created_at=p.created_at,
        updated_at=p.updated_at,
    )


def owned_project(db: Session, tenant_id: uuid.UUID, project_id: uuid.UUID, lock: bool = False) -> StudioProject:
    q = select(StudioProject).where(
        StudioProject.id == project_id, StudioProject.tenant_id == tenant_id, StudioProject.deleted_at.is_(None)
    )
    project = db.execute(
        q.with_for_update().execution_options(populate_existing=True) if lock else q
    ).scalar_one_or_none()
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found")
    return project


def _active_clip_workflow(db: Session, tenant_id: uuid.UUID, project_id: uuid.UUID) -> uuid.UUID | None:
    return db.scalar(
        select(ClipWorkflow.id)
        .where(
            ClipWorkflow.tenant_id == tenant_id,
            ClipWorkflow.project_id == project_id,
            ClipWorkflow.state.in_(ClipWorkflow.ACTIVE),
        )
        .limit(1)
    )


def _require_workflow_idle(db: Session, tenant_id: uuid.UUID, project_id: uuid.UUID) -> None:
    # Call only while holding the project row lock. Workflow admission uses that same
    # lock; no tenant lock is needed by edits/deletion, avoiding a reverse lock order.
    if _active_clip_workflow(db, tenant_id, project_id) is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "a clipping workflow is active for this project; cancel it or wait for completion",
        )


def _require_native_stage_idle(
    db: Session, tenant_id: uuid.UUID, project_id: uuid.UUID, *, allow_parallel_clips: bool = False
) -> None:
    # Call only under the project lock. Never lock job rows here: worker claims
    # take Job -> Tenant. Parallel read-only clip bundles can share a stable cut.
    kinds = ("studio_transcribe",) if allow_parallel_clips else ("studio_transcribe", "studio_clips")
    active = db.scalar(
        select(Job.id)
        .where(
            Job.tenant_id == tenant_id,
            Job.kind.in_(kinds),
            Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
            Job.options["project_id"].as_string() == str(project_id),
        )
        .limit(1)
    )
    if active is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "a transcription or clip job is already active for this project")


def _unique_name(db: Session, tenant_id: uuid.UUID, base: str) -> str:
    from video_studio.studio.sources import new_name

    taken = set(
        db.scalars(
            select(StudioProject.name).where(StudioProject.tenant_id == tenant_id, StudioProject.deleted_at.is_(None))
        )
    )
    return new_name(base[:200], taken)


def make_project(db: Session, tenant_id: uuid.UUID, body: ProjectCreate) -> StudioProject:
    if (body.upload_id is None) == (body.job_id is None):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "give an upload_id or a job_id, not both and not neither"
        )
    if body.upload_id is not None:
        upload = db.get(Upload, body.upload_id)
        if upload is None or upload.tenant_id != tenant_id or upload.status != UploadStatus.READY:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "upload not found, or not ready")
        project = StudioProject(
            tenant_id=tenant_id,
            name=_unique_name(db, tenant_id, body.name or upload.filename.rsplit(".", 1)[0] or "Untitled"),
            folder=body.folder,
            upload_id=upload.id,
            duration_ms=upload.duration_ms,
        )
    else:
        job = db.get(Job, body.job_id)
        if job is None or job.tenant_id != tenant_id or job.status.value != "succeeded" or job.purged_at is not None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found, not finished, or its files were deleted")
        if job.kind not in ("video", "studio_render", "studio_animate", "studio_cleanup", "studio_revoice"):
            raise HTTPException(status.HTTP_409_CONFLICT, "this job did not make a video")
        project = StudioProject(
            tenant_id=tenant_id,
            name=_unique_name(db, tenant_id, body.name or job.topic),
            folder=body.folder,
            kind="media",
            source_job_id=job.id,
            duration_ms=(job.result or {}).get("duration_ms"),
            tts_voice=(job.options or {}).get("voice"),
        )
    db.add(project)
    db.flush()
    return project


# ---------- jobs ----------


def _replayed_job(
    db: Session, tenant_id: uuid.UUID, kind: str, options: dict, idempotency_key: str | None
) -> JobOut | None:
    if idempotency_key:
        existing = db.execute(
            select(Job).where(Job.tenant_id == tenant_id, Job.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        if existing is not None:
            if existing.kind != kind or (existing.options or {}) != options:
                raise HTTPException(status.HTTP_409_CONFLICT, "idempotency key reused with a different request")
            return _out(existing)
    return None


def _prepare_job(
    db: Session,
    tenant_id: uuid.UUID,
    kind: str,
    topic: str,
    options: dict,
    idempotency_key: str | None = None,
    *,
    workflow_id: uuid.UUID | None = None,
) -> tuple[Job, bool]:
    """Prepare a native job inside the caller's transaction; dispatch only after commit."""
    from video_studio.quotas import clip_render_seconds
    from video_studio.usage import admit, plan_for

    # admit() locks this tenant. Checking the key while holding that lock makes simultaneous retries
    # replay the committed job, including when that first job has just used the last concurrency slot.
    now = utcnow()
    if kind == "studio_clips":
        decision = admit(
            db,
            tenant_id,
            now,
            requested_render_seconds=clip_render_seconds(options),
            transfer_workflow_id=workflow_id,
        )
    else:
        decision = admit(db, tenant_id, now)
    if idempotency_key:
        existing = db.execute(
            select(Job).where(Job.tenant_id == tenant_id, Job.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        if existing is not None:
            if existing.kind != kind or (existing.options or {}) != options:
                raise HTTPException(status.HTTP_409_CONFLICT, "idempotency key reused with a different request")
            return existing, False
    project = None
    project_id = options.get("project_id")
    if project_id and kind in ("studio_transcribe", "studio_clips"):
        # Serialize competing direct stage submissions against workflow creation.
        # Replays above remain valid even while another workflow owns the project.
        project = owned_project(db, tenant_id, uuid.UUID(project_id), lock=True)
        if workflow_id is None:
            _require_workflow_idle(db, tenant_id, project.id)
            _require_native_stage_idle(db, tenant_id, project.id, allow_parallel_clips=kind == "studio_clips")
        # The initial clip validation is outside the project lock. Recheck the
        # current transcript, which a just-completed transcription may have reset.
        if kind == "studio_clips" and not (project.transcript or {}).get("words"):
            raise HTTPException(status.HTTP_409_CONFLICT, "finding clips needs a transcript; transcribe the project first")
        if kind == "studio_clips" and project.edl:
            # Use the authoritative kept spans, not the cached duration or the
            # original recording length. The project lock protects this check
            # from an edit racing native admission or a durable handoff.
            try:
                cut_duration_ms = eo.Edl.from_json(project.edl).duration_ms
            except (KeyError, TypeError, ValueError) as exc:
                raise HTTPException(status.HTTP_409_CONFLICT, "the project cut is invalid; reset its edits") from exc
            if cut_duration_ms < int(options.get("min_seconds", 20)) * 1000:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    "edited cut is shorter than min_seconds; restore more footage or request shorter clips",
                )
    if kind == "studio_clips":
        # The earlier request validation may have raced an entitlement change. admit()
        # holds the tenant lock and refreshed the plan before creating the reservation.
        plan = plan_for(db.get(Tenant, tenant_id, populate_existing=True))
        if int(options.get("max_seconds", 60)) > plan.max_video_seconds:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                f"max_seconds exceeds this plan's {plan.max_video_seconds} s per-video limit; request shorter clips",
            )
    if not decision.allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            decision.reason,
            headers={"Retry-After": str(decision.retry_after_s or 60)},
        )
    source_upload_id = None
    if project_id:
        if project is None:
            project = owned_project(db, tenant_id, uuid.UUID(project_id))
        if project.upload_id is not None:
            # Deletion and expiry take this same lock. Hold it until the new job is committed so
            # neither can remove a source between admission and recording the active dependency.
            source = db.execute(
                select(Upload)
                .where(Upload.id == project.upload_id, Upload.tenant_id == tenant_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if source is None or source.status != UploadStatus.READY:
                raise HTTPException(
                    status.HTTP_409_CONFLICT, "the project's source upload is no longer available; upload it again"
                )
            source_upload_id = source.id
    job = Job(
        tenant_id=tenant_id,
        topic=topic[:500] or kind,
        kind=kind,
        options=options,
        source_upload_id=source_upload_id,
        idempotency_key=idempotency_key,
    )
    db.add(job)
    db.flush()
    return job, True


def _dispatch_prepared_job(db: Session, job: Job) -> None:
    from video_studio.api import _enqueue_all

    audit("studio.job_queued", job_id=str(job.id), kind=job.kind)
    _enqueue_all(db, [job])


def _dispatch_workflow_stage(job_id: uuid.UUID, kind: str) -> None:
    """Best-effort wakeup for an already committed native workflow job.

    A broker exception does not prove non-delivery. Leave the authoritative job
    row untouched; the existing lost-job reaper can resend its exact ID.
    """
    import logging

    from video_studio.worker import enqueue

    audit("studio.job_queued", job_id=str(job_id), kind=kind)
    try:
        enqueue(job_id)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "clipping workflow dispatch uncertain for native job %s (%s); lost-job recovery will retry",
            job_id,
            type(exc).__name__,
        )
        audit("studio.workflow_dispatch_uncertain", job_id=str(job_id), kind=kind)


def queue(
    db: Session,
    tenant_id: uuid.UUID,
    kind: str,
    topic: str,
    options: dict,
    idempotency_key: str | None = None,
) -> JobOut:
    """Queue a native Studio job, preserving existing idempotent replay and broker behavior."""
    try:
        job, created = _prepare_job(db, tenant_id, kind, topic, options, idempotency_key)
    except HTTPException:
        db.rollback()
        raise
    if created:
        db.commit()
        _dispatch_prepared_job(db, job)
        db.refresh(job)
    return _out(job)


IdempotencyKey = Annotated[str | None, Header(max_length=128)]


def _style(value: str | None) -> str | None:
    from video_studio.caption_styles import STYLES

    if value is not None and value not in STYLES:
        raise ValueError(f"unknown caption style; choose one of {', '.join(STYLES)}")
    return value


# ---------- media ----------


@router.post("/v1/studio/media", status_code=status.HTTP_201_CREATED, response_model=ProjectOut)
def upload_media(
    tenant_id: TenantId,
    db: DbSession,
    file: Annotated[UploadFile, File(description="a video (mp4, mov, mkv, webm) or audio (wav, mp3, m4a) file")],
    name: Annotated[str | None, Form(max_length=200)] = None,
    folder: Annotated[str, Form(max_length=200)] = "/",
) -> ProjectOut:
    """Upload a whole file in one request and get its project. Files over 512 MB, or on a bad connection, use the
    resumable POST /v1/uploads protocol, then POST /v1/studio/projects."""
    from video_studio import upload_api

    try:
        folder = clean_folder(folder)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    file.file.seek(0, 2)
    size = file.file.tell()
    file.file.seek(0)
    if size == 0:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "the file is empty")
    if size > MULTIPART_MAX_BYTES:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE, "too big for one request; use POST /v1/uploads in chunks"
        )
    created = upload_api.create_upload(
        upload_api.UploadCreate(filename=file.filename or "media", size_bytes=size, content_type=file.content_type),
        tenant_id,
        db,
    )
    offset = 0
    try:
        while chunk := file.file.read(upload_api.CHUNK_SIZE):
            upload_api._apply_chunk(tenant_id, created.id, offset, chunk)
            offset += len(chunk)
        upload_api.complete_upload(created.id, tenant_id, db)
    except HTTPException:
        db.rollback()
        upload_api.delete_upload(created.id, tenant_id, db)
        raise
    project = make_project(db, tenant_id, ProjectCreate(upload_id=created.id, name=name, folder=folder))
    db.commit()
    audit("studio.project_created", project_id=str(project.id), via="multipart")
    return _out_project(db, project)


class ImportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=12, max_length=2048, description="an https link to a media file")
    filename: str | None = Field(default=None, max_length=200, description="needed when the link has no file extension")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    folder: Folder = "/"

    @field_validator("url")
    @classmethod
    def _https(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("only https links can be imported")
        try:
            parts = urlsplit(v)
            parts.port  # noqa: B018  (raises ValueError on a bad port)
        except ValueError as exc:
            raise ValueError("link is not a valid https URL") from exc
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("link is not a valid https URL")
        if parts.username or parts.password:
            raise ValueError("link must not contain a username or password")
        return v

    @field_validator("folder")
    @classmethod
    def _folder(cls, v: str) -> str:
        return clean_folder(v)


@router.post("/v1/studio/media/import", status_code=status.HTTP_202_ACCEPTED, response_model=JobOut)
def import_media(
    body: ImportBody, tenant_id: TenantId, db: DbSession, idempotency_key: IdempotencyKey = None
) -> JobOut:
    """Fetch a media file from a public https link, check it like an upload, and make its project (the job's result
    has project_id). Links to private networks are refused."""
    from video_studio.providers import netguard
    from video_studio.providers.base import ProviderError

    try:
        netguard.require_public_https(body.url)
    except ProviderError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"cannot import that link: {exc}") from exc
    return queue(db, tenant_id, "studio_import", body.url.split("?")[0][-120:], body.model_dump(), idempotency_key)


# ---------- projects ----------


@router.post("/v1/studio/projects", status_code=status.HTTP_201_CREATED, response_model=ProjectOut)
def create_project(
    body: ProjectCreate, tenant_id: TenantId, db: DbSession, idempotency_key: IdempotencyKey = None
) -> ProjectOut:
    """Create an editable project, or replay the original creation using a tenant-scoped key."""
    request_hash = None
    if idempotency_key is not None:
        if not idempotency_key.strip():
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "idempotency key must not be empty")
        # Hash the validated creation request, not the mutable project name or source state.
        canonical = json.dumps(body.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        request_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        # Serialize same-tenant creation requests before reading the receipt. The DB uniqueness
        # constraint is the durable invariant; the tenant lock avoids racing inserts.
        db.execute(select(Tenant.id).where(Tenant.id == tenant_id).with_for_update()).scalar_one()
        existing = db.execute(
            select(StudioProject).where(
                StudioProject.tenant_id == tenant_id, StudioProject.creation_key == idempotency_key
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.creation_request_hash != request_hash:
                raise HTTPException(status.HTTP_409_CONFLICT, "idempotency key reused with a different request")
            if existing.deleted_at is not None:
                raise HTTPException(status.HTTP_410_GONE, "the project created by this request was deleted")
            return _out_project(db, existing)
    project = make_project(db, tenant_id, body)
    project.creation_key = idempotency_key
    project.creation_request_hash = request_hash
    db.commit()
    audit("studio.project_created", project_id=str(project.id), via="api")
    return _out_project(db, project)


@router.get("/v1/studio/projects", response_model=list[ProjectOut])
def list_projects(
    tenant_id: TenantId,
    db: DbSession,
    folder: Annotated[str | None, Query(max_length=200)] = None,
    recursive: bool = False,
    q: Annotated[str | None, Query(max_length=200, description="words in the name or the transcript")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    before: datetime | None = None,
    upload_id: uuid.UUID | None = None,
) -> list[ProjectOut]:
    query = select(StudioProject).where(StudioProject.tenant_id == tenant_id, StudioProject.deleted_at.is_(None))
    if upload_id is not None:
        query = query.where(StudioProject.upload_id == upload_id)
    if folder is not None:
        try:
            folder = clean_folder(folder)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        prefix = folder.rstrip("/") + "/"
        query = query.where(
            or_(StudioProject.folder == folder, StudioProject.folder.startswith(prefix))
            if recursive
            else StudioProject.folder == folder
        )
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        query = query.where(
            or_(
                StudioProject.name.ilike(like, escape="\\"),
                cast(StudioProject.transcript, String).ilike(like, escape="\\"),
            )
        )
    if before:
        query = query.where(StudioProject.created_at < before)
    rows = db.execute(query.order_by(StudioProject.created_at.desc()).limit(limit)).scalars()
    return [_out_project(db, p) for p in rows]


class FolderOut(BaseModel):
    folder: str
    projects: int


@router.get("/v1/studio/folders", response_model=list[FolderOut])
def list_folders(tenant_id: TenantId, db: DbSession) -> list[FolderOut]:
    rows = db.execute(
        select(StudioProject.folder, func.count())
        .where(StudioProject.tenant_id == tenant_id, StudioProject.deleted_at.is_(None))
        .group_by(StudioProject.folder)
        .order_by(StudioProject.folder)
    ).all()
    return [FolderOut(folder=f, projects=n) for f, n in rows]


@router.get("/v1/studio/projects/{project_id}", response_model=ProjectOut)
def get_project(project_id: uuid.UUID, tenant_id: TenantId, db: DbSession) -> ProjectOut:
    return _out_project(db, owned_project(db, tenant_id, project_id))


@router.patch("/v1/studio/projects/{project_id}", response_model=ProjectOut)
def update_project(project_id: uuid.UUID, body: ProjectUpdate, tenant_id: TenantId, db: DbSession) -> ProjectOut:
    project = owned_project(db, tenant_id, project_id, lock=True)
    if body.name is not None and body.name != project.name:
        project.name = _unique_name(db, tenant_id, body.name)
    if body.folder is not None:
        project.folder = body.folder
    db.commit()
    return _out_project(db, project)


@router.delete("/v1/studio/projects/{project_id}", response_model=ProjectOut)
def delete_project(project_id: uuid.UUID, tenant_id: TenantId, db: DbSession) -> ProjectOut:
    """Remove the project, its transcript and its edit history. The media (an upload or a job's video) stays."""
    project = owned_project(db, tenant_id, project_id, lock=True)
    _require_workflow_idle(db, tenant_id, project.id)
    _require_native_stage_idle(db, tenant_id, project.id)
    out = _out_project(db, project)
    project.deleted_at = utcnow()
    project.transcript = project.edl = None
    db.commit()
    audit("studio.project_deleted", project_id=str(project_id))
    return out


# ---------- words ----------


class TranscribeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Literal[*WHISPER_MODELS] | None = Field(
        default=None, description="speech model size; the server default if left out"
    )
    language: str | None = Field(
        default=None, pattern=r"^[a-z]{2,3}$", description="ISO 639-1 code; detected if left out"
    )


@router.post("/v1/studio/projects/{project_id}/transcribe", status_code=status.HTTP_202_ACCEPTED, response_model=JobOut)
def transcribe(
    project_id: uuid.UUID,
    body: TranscribeBody,
    tenant_id: TenantId,
    db: DbSession,
    idempotency_key: IdempotencyKey = None,
) -> JobOut:
    """Transcribe with word timings. Run again to redo it (the cut is cleared, as word numbers change)."""
    project = owned_project(db, tenant_id, project_id)
    opts = {"project_id": str(project.id), **body.model_dump(exclude_none=True)}
    return queue(db, tenant_id, "studio_transcribe", project.name, opts, idempotency_key)


@router.get("/v1/studio/projects/{project_id}/transcript")
def get_transcript(
    project_id: uuid.UUID,
    tenant_id: TenantId,
    db: DbSession,
    format: Annotated[Literal["json", "txt", "srt", "vtt"], Query()] = "json",
    edited: Annotated[bool, Query(description="the transcript of the current cut, retimed")] = False,
) -> Response:
    project = owned_project(db, tenant_id, project_id)
    if not project.transcript:
        raise HTTPException(status.HTTP_409_CONFLICT, "the project has no transcript yet; POST .../transcribe")
    transcript = tr.Transcript.from_json(project.transcript)
    edl = eo.Edl.from_json(project.edl) if (edited and project.edl) else None
    body, content_type = tr.render(transcript, format, edl)
    return Response(body, media_type=content_type)


# ---------- edits ----------


class EditOut(BaseModel):
    id: uuid.UUID
    seq: int
    label: str
    actor: str
    ops: list[dict]
    diff: dict
    undone: bool
    created_at: datetime


class EditApplied(BaseModel):
    edit: EditOut
    project: ProjectOut


def _edit_out(e: StudioEdit) -> EditOut:
    return EditOut(
        id=e.id,
        seq=e.seq,
        label=e.label,
        actor=e.actor,
        ops=e.ops,
        diff=e.diff,
        undone=e.undone_at is not None,
        created_at=e.created_at,
    )


def apply_edit(
    db: Session, tenant_id: uuid.UUID, project_id: uuid.UUID, body: textedit.TextEditRequest, actor: str
) -> EditApplied:
    from video_studio.studio.jobs import record_edit

    project = owned_project(db, tenant_id, project_id, lock=True)
    _require_workflow_idle(db, tenant_id, project.id)
    _require_native_stage_idle(db, tenant_id, project.id)
    if not project.transcript or not project.duration_ms:
        raise HTTPException(status.HTTP_409_CONFLICT, "the project has no transcript yet; POST .../transcribe")
    words = tr.Transcript.from_json(project.transcript).words
    before = eo.Edl.from_json(project.edl) if project.edl else textedit.whole(project.duration_ms)
    try:
        after = textedit.apply_ops(body.ops, words, before, project.duration_ms)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    diff = textedit.describe(words, before, after)
    label = body.label or ", ".join(op.op for op in body.ops)[:200]
    row = record_edit(
        db,
        project,
        label,
        actor,
        [op.model_dump(mode="json") for op in body.ops],
        before if project.edl else None,
        after,
        diff,
    )
    db.commit()
    audit("studio.edit", project_id=str(project_id), actor=actor, ops=len(body.ops))
    return EditApplied(edit=_edit_out(row), project=_out_project(db, project))


@router.post("/v1/studio/projects/{project_id}/edits", response_model=EditApplied)
def post_edit(project_id: uuid.UUID, body: textedit.TextEditRequest, tenant_id: TenantId, db: DbSession) -> EditApplied:
    """Edit the media by editing its words. Operations name words by their number in the source transcript, so
    several can be sent together and none shifts another. Returns what changed. Nothing is rendered: POST .../render."""
    return apply_edit(db, tenant_id, project_id, body, "api")


@router.get("/v1/studio/projects/{project_id}/edits", response_model=list[EditOut])
def list_edits(project_id: uuid.UUID, tenant_id: TenantId, db: DbSession) -> list[EditOut]:
    owned_project(db, tenant_id, project_id)
    rows = db.execute(select(StudioEdit).where(StudioEdit.project_id == project_id).order_by(StudioEdit.seq)).scalars()
    return [_edit_out(e) for e in rows]


@router.post("/v1/studio/projects/{project_id}/edits/undo", response_model=EditApplied)
def undo_edit(project_id: uuid.UUID, tenant_id: TenantId, db: DbSession) -> EditApplied:
    """Take back the latest edit that is still in force, and put the cut it replaced back."""
    project = owned_project(db, tenant_id, project_id, lock=True)
    _require_workflow_idle(db, tenant_id, project.id)
    _require_native_stage_idle(db, tenant_id, project.id)
    row = db.execute(
        select(StudioEdit)
        .where(StudioEdit.project_id == project_id, StudioEdit.undone_at.is_(None))
        .order_by(StudioEdit.seq.desc())
        .limit(1)
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "there is no edit to undo")
    row.undone_at = utcnow()
    project.edl = row.edl_before
    db.commit()
    audit("studio.edit_undone", project_id=str(project_id), seq=row.seq)
    return EditApplied(edit=_edit_out(row), project=_out_project(db, project))


# ---------- output ----------


class RenderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    aspect: Literal["source", "9:16"] = "source"
    caption_style: str | None = Field(
        default=None, description="burn captions from the edited words (GET /v1/caption-styles)"
    )
    normalize: bool = True

    @field_validator("caption_style")
    @classmethod
    def _known_style(cls, v: str | None) -> str | None:
        return _style(v)


@router.post("/v1/studio/projects/{project_id}/render", status_code=status.HTTP_202_ACCEPTED, response_model=JobOut)
def render(
    project_id: uuid.UUID, body: RenderBody, tenant_id: TenantId, db: DbSession, idempotency_key: IdempotencyKey = None
) -> JobOut:
    """Render the current cut. The finished job's files (GET /v1/jobs/{id}/files, signed links) are the video, the
    edited transcript and captions, and the cut as edit.otio, edit.fcpxml and edit.edl for a desktop editor."""
    project = owned_project(db, tenant_id, project_id)
    return queue(
        db,
        tenant_id,
        "studio_render",
        project.name,
        {"project_id": str(project.id), **body.model_dump()},
        idempotency_key,
    )


class ClipsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    count: int = Field(default=3, ge=1, le=10)
    min_seconds: int = Field(default=20, ge=5, le=120)
    max_seconds: int = Field(default=60, ge=10, le=180)
    caption_style: str | None = "pop"

    @field_validator("caption_style")
    @classmethod
    def _known_style(cls, v: str | None) -> str | None:
        return _style(v)


def _clip_options(
    db: Session, tenant_id: uuid.UUID, project: StudioProject, body: ClipsBody, *, require_transcript: bool = True
) -> dict:
    if body.max_seconds <= body.min_seconds:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "max_seconds must be more than min_seconds")
    has_words = bool((project.transcript or {}).get("words"))
    if require_transcript and not has_words:
        raise HTTPException(status.HTTP_409_CONFLICT, "finding clips needs a transcript; transcribe the project first")
    if project.upload_id is not None:
        source = db.get(Upload, project.upload_id)
        if source is not None and source.tenant_id == tenant_id:
            if not source.width:
                raise HTTPException(status.HTTP_409_CONFLICT, "clips are vertical videos; this project is audio only")
            # A new workflow cannot produce transcript-based clips from a verified
            # video without audio or a recording shorter than its minimum requested clip.
            # Refuse before reserving quota or dispatching transcription. Unknown
            # legacy metadata still needs the native worker's actual media probe.
            if not has_words and source.status == UploadStatus.READY:
                if source.has_audio is False:
                    raise HTTPException(status.HTTP_409_CONFLICT, "clipping needs a recording with an audio track")
                if source.duration_ms is not None and 0 < source.duration_ms < body.min_seconds * 1000:
                    raise HTTPException(
                        status.HTTP_422_UNPROCESSABLE_CONTENT,
                        "recording is shorter than min_seconds; request shorter clips or upload a longer recording",
                    )
    from video_studio.usage import plan_for

    plan = plan_for(db.get(Tenant, tenant_id))
    if body.max_seconds > plan.max_video_seconds:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"max_seconds exceeds this plan's {plan.max_video_seconds} s per-video limit; request shorter clips",
        )
    return {"project_id": str(project.id), **body.model_dump()}


@router.post("/v1/studio/projects/{project_id}/clips", status_code=status.HTTP_202_ACCEPTED, response_model=JobOut)
def make_clips(
    project_id: uuid.UUID, body: ClipsBody, tenant_id: TenantId, db: DbSession, idempotency_key: IdempotencyKey = None
) -> JobOut:
    """Pick the strongest 9:16 highlights of a video's current cut and render each with captions (clip-1.mp4 ...)."""
    if body.max_seconds <= body.min_seconds:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "max_seconds must be more than min_seconds")
    project = owned_project(db, tenant_id, project_id)
    options = {"project_id": str(project.id), **body.model_dump()}
    if replay := _replayed_job(db, tenant_id, "studio_clips", options, idempotency_key):
        return replay
    options = _clip_options(db, tenant_id, project, body)
    return queue(
        db,
        tenant_id,
        "studio_clips",
        project.name,
        options,
        idempotency_key,
    )


# ---------- durable clip workflow ----------


class ClipWorkflowSettingsOut(BaseModel):
    """Only customer-selected settings, not raw stored request metadata."""

    count: int
    min_seconds: int
    max_seconds: int
    caption_style: str | None


class ClipWorkflowOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: uuid.UUID
    project_id: uuid.UUID
    state: Literal["transcribing", "waiting", "clipping", "succeeded", "failed", "cancelled"]
    transcribe_job_id: uuid.UUID | None
    clips_job_id: uuid.UUID | None
    error: str | None
    created_at: datetime
    settings: ClipWorkflowSettingsOut = Field(validation_alias="options")
    cancel_pending: bool = False


def _workflow_out(db: Session, workflow: ClipWorkflow) -> ClipWorkflowOut:
    out = ClipWorkflowOut.model_validate(workflow, from_attributes=True)
    if workflow.state in ClipWorkflow.ACTIVE:
        job_id = workflow.clips_job_id or workflow.transcribe_job_id
        if job_id is not None:
            out.cancel_pending = bool(
                db.scalar(
                    select(Job.cancel_requested).where(
                        Job.id == job_id,
                        Job.tenant_id == workflow.tenant_id,
                        Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
                    )
                )
            )
    return out


def _lock_workflow_tenant(db: Session, tenant_id: uuid.UUID) -> Tenant:
    return db.execute(
        select(Tenant).where(Tenant.id == tenant_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one()


@router.post(
    "/v1/studio/projects/{project_id}/clip-workflows",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ClipWorkflowOut,
)
def start_clip_workflow(
    project_id: uuid.UUID,
    body: ClipsBody,
    tenant_id: TenantId,
    db: DbSession,
    idempotency_key: IdempotencyKey = None,
) -> ClipWorkflowOut:
    """Persist the first job and workflow together. The worker owns subsequent stage admission."""
    if not idempotency_key or not idempotency_key.strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "an Idempotency-Key is required")
    tenant = _lock_workflow_tenant(db, tenant_id)
    existing = db.scalar(
        select(ClipWorkflow).where(
            ClipWorkflow.tenant_id == tenant_id, ClipWorkflow.creation_key == idempotency_key
        )
    )
    options = body.model_dump()
    if existing is not None:
        if existing.project_id != project_id or existing.options != options:
            raise HTTPException(status.HTTP_409_CONFLICT, "idempotency key reused with a different workflow request")
        return _workflow_out(db, existing)
    project = owned_project(db, tenant_id, project_id, lock=True)
    if project.upload_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "clipping workflows require an uploaded recording")
    _require_workflow_idle(db, tenant_id, project.id)
    # A previously admitted direct transcription can reset the transcript/cut.
    # Do not race it or duplicate an already admitted direct clip bundle.
    _require_native_stage_idle(db, tenant_id, project.id)
    from video_studio.quotas import clip_render_seconds
    from video_studio.usage import admit, plan_for

    clip_options = _clip_options(db, tenant_id, project, body, require_transcript=False)
    # Refuse an impossible bundle before spending transcription resources. The workflow
    # row commits its reservation with transcription, or the native clip job reserves it
    # immediately if a transcript is already ready.
    decision = admit(db, tenant_id, utcnow(), requested_render_seconds=clip_render_seconds(clip_options))
    if not decision.allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            decision.reason,
            headers={"Retry-After": str(decision.retry_after_s or 60)},
        )
    # Bound waiting workflow work as well as native jobs, without changing commercial plan limits.
    active_count = (
        db.scalar(
            select(func.count())
            .select_from(ClipWorkflow)
            .where(ClipWorkflow.tenant_id == tenant_id, ClipWorkflow.state.in_(ClipWorkflow.ACTIVE))
        )
        or 0
    )
    if active_count >= plan_for(tenant).max_concurrent_jobs:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "clipping workflow concurrency limit reached",
            headers={"Retry-After": "60"},
        )
    ready = bool((project.transcript or {}).get("words"))
    kind = "studio_clips" if ready else "studio_transcribe"
    job_options = clip_options if ready else {"project_id": str(project.id)}
    job, _ = _prepare_job(db, tenant_id, kind, project.name, job_options)
    workflow = ClipWorkflow(
        tenant_id=tenant_id,
        project_id=project.id,
        upload_id=project.upload_id,
        creation_key=idempotency_key,
        options=options,
        state="clipping" if ready else "transcribing",
        transcribe_job_id=None if ready else job.id,
        clips_job_id=job.id if ready else None,
    )
    db.add(workflow)
    db.commit()
    _dispatch_workflow_stage(job.id, job.kind)
    db.refresh(workflow)
    return _workflow_out(db, workflow)


def _workflow_view(workflow: ClipWorkflow, cancel_requested: bool | None) -> ClipWorkflowOut:
    out = ClipWorkflowOut.model_validate(workflow, from_attributes=True)
    out.cancel_pending = workflow.state in ClipWorkflow.ACTIVE and bool(cancel_requested)
    return out


def _workflow_rows(tenant_id: uuid.UUID):
    # Keep the workflow and current native job in one read snapshot. Never join
    # a foreign tenant's job, even if a historical pointer is inconsistent.
    return (
        select(ClipWorkflow, Job.cancel_requested)
        .outerjoin(
            Job,
            and_(
                Job.id == func.coalesce(ClipWorkflow.clips_job_id, ClipWorkflow.transcribe_job_id),
                Job.tenant_id == ClipWorkflow.tenant_id,
                Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
            ),
        )
        .where(ClipWorkflow.tenant_id == tenant_id)
    )


@router.get("/v1/studio/clip-workflows", response_model=list[ClipWorkflowOut])
def list_clip_workflows(
    tenant_id: TenantId,
    db: DbSession,
    project_id: uuid.UUID | None = None,
    active_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    before: uuid.UUID | None = None,
) -> list[ClipWorkflowOut]:
    """Discover saved workflows without browser storage; page newest first using the last returned ID."""
    query = _workflow_rows(tenant_id)
    if project_id is not None:
        query = query.where(ClipWorkflow.project_id == project_id)
    if active_only:
        query = query.where(ClipWorkflow.state.in_(ClipWorkflow.ACTIVE))
    if before is not None:
        anchor_query = select(ClipWorkflow.created_at).where(
            ClipWorkflow.tenant_id == tenant_id, ClipWorkflow.id == before
        )
        if project_id is not None:
            anchor_query = anchor_query.where(ClipWorkflow.project_id == project_id)
        # The cursor can become terminal between requests; it is still a valid anchor.
        anchor = db.scalar(anchor_query)
        if anchor is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "clipping workflow cursor not found")
        query = query.where(
            or_(
                ClipWorkflow.created_at < anchor,
                and_(ClipWorkflow.created_at == anchor, ClipWorkflow.id < before),
            )
        )
    rows = db.execute(query.order_by(ClipWorkflow.created_at.desc(), ClipWorkflow.id.desc()).limit(limit))
    return [_workflow_view(workflow, cancel_requested) for workflow, cancel_requested in rows]


@router.get("/v1/studio/clip-workflows/{workflow_id}", response_model=ClipWorkflowOut)
def get_clip_workflow(workflow_id: uuid.UUID, tenant_id: TenantId, db: DbSession) -> ClipWorkflowOut:
    row = db.execute(_workflow_rows(tenant_id).where(ClipWorkflow.id == workflow_id)).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "clipping workflow not found")
    return _workflow_view(*row)


@router.post("/v1/studio/clip-workflows/{workflow_id}/cancel", response_model=ClipWorkflowOut)
def cancel_clip_workflow(workflow_id: uuid.UUID, tenant_id: TenantId, db: DbSession) -> ClipWorkflowOut:
    """Cancel the current native stage or the pending handoff, without a browser-side race."""
    # The native worker claims Job -> Tenant. Lock in that order, then the workflow.
    # A handoff can replace the stage pointer between the optimistic read and locking;
    # roll back and re-read instead of taking a second job lock under the tenant lock.
    for _ in range(3):
        pointers = db.execute(
            select(ClipWorkflow.clips_job_id, ClipWorkflow.transcribe_job_id).where(
                ClipWorkflow.id == workflow_id, ClipWorkflow.tenant_id == tenant_id
            )
        ).one_or_none()
        if pointers is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "clipping workflow not found")
        job_id = pointers[0] or pointers[1]
        job = None
        if job_id is not None:
            job = db.scalar(
                select(Job)
                .where(Job.id == job_id, Job.tenant_id == tenant_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        _lock_workflow_tenant(db, tenant_id)
        workflow = db.scalar(
            select(ClipWorkflow)
            .where(ClipWorkflow.id == workflow_id, ClipWorkflow.tenant_id == tenant_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if workflow is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "clipping workflow not found")
        if (workflow.clips_job_id or workflow.transcribe_job_id) != job_id:
            db.rollback()
            continue
        if workflow.state not in ClipWorkflow.ACTIVE:
            return _workflow_out(db, workflow)
        if job is None:
            workflow.state, workflow.error = "failed", "workflow job is missing"
        elif job.status == JobStatus.RUNNING:
            # Preserve active source/quota ownership until the native worker terminates.
            job.cancel_requested = True
        elif job.status == JobStatus.QUEUED:
            job.cancel_requested = True
            job.status, job.finished_at = JobStatus.CANCELLED, utcnow()
            workflow.state, workflow.error = "cancelled", None
        elif job.status == JobStatus.SUCCEEDED:
            # Completed clips remain available. Completed transcription can be stopped
            # before the next stage starts, while holding the handoff's same locks.
            workflow.state = "succeeded" if workflow.clips_job_id else "cancelled"
            workflow.error = None
        elif job.status == JobStatus.CANCELLED:
            workflow.state, workflow.error = "cancelled", job.error
        else:
            workflow.state, workflow.error = "failed", job.error
        db.commit()
        return _workflow_out(db, workflow)
    raise HTTPException(status.HTTP_409_CONFLICT, "clipping stage changed; retry cancellation")


def _advance_clip_workflow(db: Session, workflow_id: uuid.UUID, tenant_id: uuid.UUID) -> None:
    # Same tenant-first order as admission. No job row locks: the native worker claims job then tenant.
    _lock_workflow_tenant(db, tenant_id)
    workflow = db.scalar(
        select(ClipWorkflow)
        .where(ClipWorkflow.id == workflow_id, ClipWorkflow.tenant_id == tenant_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    now = utcnow()
    if workflow is None or workflow.state not in ClipWorkflow.ACTIVE or workflow.next_check_at > now:
        return
    workflow.next_check_at = now + timedelta(seconds=60)
    job_id = workflow.clips_job_id or workflow.transcribe_job_id
    job = db.get(Job, job_id) if job_id is not None else None
    if job is None or job.tenant_id != tenant_id:
        workflow.state, workflow.error = "failed", "workflow job is missing"
        return
    if job.status in (JobStatus.QUEUED, JobStatus.RUNNING):
        return
    if job.status != JobStatus.SUCCEEDED:
        workflow.state = "cancelled" if job.status == JobStatus.CANCELLED else "failed"
        workflow.error = job.error
        return
    if workflow.clips_job_id is not None:
        workflow.state, workflow.error = "succeeded", None
        return
    # A cooperative transcription worker can finish just after cancellation was
    # requested. Its success must never silently trigger the next paid render.
    if job.cancel_requested:
        workflow.state, workflow.error = "cancelled", None
        return
    # An unfinished handoff is retryable for one hour after transcription, not indefinitely.
    if job.finished_at is None or now >= job.finished_at + timedelta(hours=1):
        workflow.state, workflow.error = "failed", workflow.error or "clipping handoff expired"
        return
    try:
        project = owned_project(db, tenant_id, workflow.project_id, lock=True)
        if project.upload_id != workflow.upload_id:
            raise HTTPException(status.HTTP_409_CONFLICT, "the project's source changed")
        opts = _clip_options(db, tenant_id, project, ClipsBody.model_validate(workflow.options))
        # Re-admit against current entitlements, replacing only this workflow's own
        # reservation. The native job and stage pointer commit together below.
        clips, _ = _prepare_job(db, tenant_id, "studio_clips", project.name, opts, workflow_id=workflow.id)
    except HTTPException as exc:
        if exc.status_code == 429 and int((exc.headers or {}).get("Retry-After", "60")) <= 60:
            workflow.state, workflow.error = "waiting", str(exc.detail)
        else:
            workflow.state, workflow.error = "failed", str(exc.detail)
        return
    workflow.clips_job_id, workflow.state, workflow.error = clips.id, "clipping", None
    # The job and pointer become visible in one commit. A crash before broker delivery is
    # repaired by the existing lost-job reaper, not by creating another clip job.
    db.commit()
    _dispatch_workflow_stage(clips.id, clips.kind)


def advance_clip_workflows() -> None:
    """Bounded, multi-worker-safe reconciliation; no dependency on a connected browser."""
    import logging

    with session_scope() as db:
        due = db.execute(
            select(ClipWorkflow.id, ClipWorkflow.tenant_id, ClipWorkflow.next_check_at)
            .where(ClipWorkflow.state.in_(ClipWorkflow.ACTIVE), ClipWorkflow.next_check_at <= utcnow())
            .order_by(ClipWorkflow.next_check_at, ClipWorkflow.id)
            .limit(50)
        ).all()
    for workflow_id, tenant_id, due_at in due:
        try:
            with session_scope() as db:
                _advance_clip_workflow(db, workflow_id, tenant_id)
        except Exception:
            logging.getLogger(__name__).exception("clipping workflow reconciliation failed: %s", workflow_id)
            # The failed transaction rolled back its next_check_at change. Move only
            # the same still-due row to the back of the queue, so a batch of failing
            # workflows cannot repeatedly starve other customers. A concurrent
            # successful advance or cancellation must never be overwritten.
            try:
                with session_scope() as db:
                    db.execute(
                        update(ClipWorkflow)
                        .where(
                            ClipWorkflow.id == workflow_id,
                            ClipWorkflow.tenant_id == tenant_id,
                            ClipWorkflow.state.in_(ClipWorkflow.ACTIVE),
                            ClipWorkflow.next_check_at == due_at,
                        )
                        .values(next_check_at=utcnow() + timedelta(seconds=60))
                    )
            except Exception:
                logging.getLogger(__name__).exception("clipping workflow retry deferral failed: %s", workflow_id)


class CleanupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    denoise: bool = True
    eq: bool = True
    target_lufs: float = Field(default=-16.0, ge=-30, le=-10, allow_inf_nan=False)


@router.post("/v1/studio/projects/{project_id}/cleanup", status_code=status.HTTP_202_ACCEPTED, response_model=JobOut)
def cleanup(
    project_id: uuid.UUID, body: CleanupBody, tenant_id: TenantId, db: DbSession, idempotency_key: IdempotencyKey = None
) -> JobOut:
    """Denoise, equalise and level the sound. Makes a new project with the same words and cut; the original stays."""
    project = owned_project(db, tenant_id, project_id)
    return queue(
        db,
        tenant_id,
        "studio_cleanup",
        project.name,
        {"project_id": str(project.id), **body.model_dump()},
        idempotency_key,
    )


class RevoiceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    from_word: int = Field(ge=0)
    to_word: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=500, description="what to say instead")
    voice: str | None = Field(
        default=None,
        min_length=4,
        max_length=80,
        pattern=r"^([a-z][fm]_[a-z0-9]+|voicebox:[A-Za-z0-9][A-Za-z0-9_-]{0,63})$",
    )
    speed: float | None = Field(default=None, ge=0.7, le=1.3, allow_inf_nan=False)

    @field_validator("text")
    @classmethod
    def _tidy(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("text is empty")
        return v


@router.post("/v1/studio/projects/{project_id}/revoice", status_code=status.HTTP_202_ACCEPTED, response_model=JobOut)
def revoice(
    project_id: uuid.UUID, body: RevoiceBody, tenant_id: TenantId, db: DbSession, idempotency_key: IdempotencyKey = None
) -> JobOut:
    """Say a phrase again: words from_word to to_word are replaced by `text`, spoken in a text-to-speech voice and
    spliced in. Needs a voice: the project's own when it was made from a generated video, else `voice`. Makes a new
    project; the original stays."""
    if body.to_word < body.from_word:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "to_word must not be before from_word")
    project = owned_project(db, tenant_id, project_id)
    if not project.transcript:
        raise HTTPException(status.HTTP_409_CONFLICT, "the project has no transcript yet; POST .../transcribe")
    n = len(project.transcript["words"])
    if body.to_word >= n:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"the project has words 0 to {n - 1}")
    if not (body.voice or project.tts_voice):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "give a voice: this project has no voice of its own")
    from video_studio.api import _check_voice

    _check_voice(db, tenant_id, body.voice)
    return queue(
        db,
        tenant_id,
        "studio_revoice",
        project.name,
        {"project_id": str(project.id), **body.model_dump(exclude_none=True)},
        idempotency_key,
    )


@router.get("/v1/studio/projects/{project_id}/timeline")
def export_timeline(
    project_id: uuid.UUID,
    tenant_id: TenantId,
    db: DbSession,
    format: Annotated[Literal["otio", "fcpxml", "edl"], Query()] = "otio",
) -> Response:
    """The current cut as a timeline for a desktop editor: OpenTimelineIO, FCPXML 1.10 or a CMX3600 EDL."""
    from video_studio.render import RenderError
    from video_studio.studio import timeline_export as te
    from video_studio.studio.jobs import project_edl
    from video_studio.studio.sources import locate

    project = owned_project(db, tenant_id, project_id)
    db.commit()  # probing the media can take a while
    try:
        source = locate(get_settings(), project)
    except RenderError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    edl = project_edl(project, source.duration_ms)
    words = []
    if project.transcript:
        words = [w for _, w in tr.edited_words(edl, tr.Transcript.from_json(project.transcript).words)]
    src = te.ExportSource(
        project.name,
        project.name,
        source.duration_ms,
        source.width or 1920,
        source.height or 1080,
        source.fps,
        source.has_audio,
    )
    fn, content_type, ext = te.EXPORTERS[format]
    if format == "edl":
        text = fn(edl, src, project.name)
    else:
        text = fn(edl, src, [te.ExportCaption(t, a, b) for a, b, t in tr.cues(words)], project.name)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", project.name)[:80] or "edit"
    return Response(
        text, media_type=content_type, headers={"Content-Disposition": f'attachment; filename="{safe}{ext}"'}
    )


# ---------- natural-language editing (the agent) ----------


class InstructionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instruction: str = Field(
        min_length=3, max_length=2000, description='e.g. "tighten the intro" or "cut the first minute"'
    )
    render: bool = Field(default=False, description="also render the result (counts against the quota)")


class InstructionOut(BaseModel):
    conversation_id: uuid.UUID
    run_id: uuid.UUID
    status: str
    reply: str | None
    edits: list[EditOut]
    diff: dict | None
    jobs: list[uuid.UUID]


@router.post("/v1/studio/projects/{project_id}/instructions", response_model=InstructionOut)
def instruct(project_id: uuid.UUID, body: InstructionBody, tenant_id: TenantId, db: DbSession) -> InstructionOut:
    """Tell the editing agent what you want in plain words. It reads the transcript and edits the cut with the same
    tools as POST .../edits, inside the agent's usual budget, permissions and history (see GET /v1/agent/conversations).
    The answer lists the edits it made and their combined diff; undo them with POST .../edits/undo."""
    from video_studio import agent_api
    from video_studio.db import AgentConversation, AgentRun

    owned_project(db, tenant_id, project_id)
    started = utcnow()
    conversation = agent_api.create_conversation(
        agent_api.ConversationCreate(title=f"Edit: {body.instruction[:80]}"), tenant_id, db
    )
    text = (
        f"Edit the studio project {project_id}. Read its transcript, then make the edit with edit_transcript. "
        f"Do not render unless asked. Instruction: {body.instruction}"
    )
    if body.render:
        text += " Then render the project with render_project."
    turn = agent_api.send_message(conversation.id, agent_api.MessageCreate(text=text), tenant_id, db, Response(), True)
    run = db.get(AgentRun, turn.run.id)
    edits = (
        db.execute(
            select(StudioEdit)
            .where(StudioEdit.project_id == project_id, StudioEdit.actor == "agent", StudioEdit.created_at >= started)
            .order_by(StudioEdit.seq)
        )
        .scalars()
        .all()
    )
    diff = None
    project = owned_project(db, tenant_id, project_id)
    if edits and project.transcript and project.duration_ms:
        words = tr.Transcript.from_json(project.transcript).words
        first_before = (
            eo.Edl.from_json(edits[0].edl_before) if edits[0].edl_before else textedit.whole(project.duration_ms)
        )
        diff = textedit.describe(words, first_before, eo.Edl.from_json(edits[-1].edl_after))
    jobs = (
        db.execute(
            select(Job.id).where(Job.tenant_id == tenant_id, Job.kind.like("studio_%"), Job.created_at >= started)
        )
        .scalars()
        .all()
    )
    audit("studio.instruction", project_id=str(project_id), edits=len(edits))
    assert run is not None and isinstance(db.get(AgentConversation, conversation.id), AgentConversation)
    return InstructionOut(
        conversation_id=conversation.id,
        run_id=run.id,
        status=run.status,
        reply=turn.reply,
        edits=[_edit_out(e) for e in edits],
        diff=diff,
        jobs=list(jobs),
    )


# ---------- animated video ----------


class AnimateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: str = Field(min_length=3, max_length=500)
    format: Literal["short_reflection", "short_reflection_vertical", "long_listicle"] = "short_reflection"
    aspect: Literal["16:9", "9:16"] = "16:9"
    name: str | None = Field(default=None, min_length=1, max_length=200)
    folder: Folder = "/"

    @field_validator("topic")
    @classmethod
    def _topic(cls, v: str) -> str:
        v = " ".join(v.split())
        if len(v) < 3:
            raise ValueError("topic must have at least 3 visible characters")
        return v

    @field_validator("folder")
    @classmethod
    def _folder(cls, v: str) -> str:
        return clean_folder(v)


@router.post("/v1/studio/animations", status_code=status.HTTP_202_ACCEPTED, response_model=JobOut)
def animate(body: AnimateBody, tenant_id: TenantId, db: DbSession, idempotency_key: IdempotencyKey = None) -> JobOut:
    """Make a whole animated video from a topic: script, voice, pictures and animation. The result's project_id is the
    new project, already transcribed, so it can be edited like any other. Costs the operator provider fees."""
    if get_settings().studio_animation == "off":
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "animated videos are not switched on for this server")
    return queue(db, tenant_id, "studio_animate", body.topic, body.model_dump(), idempotency_key)


# ---------- account ----------


class UsageOut(BaseModel):
    days: int
    since: datetime
    totals: dict[str, dict]
    daily: dict[str, dict[str, float]]


@router.get("/v1/studio/usage", response_model=UsageOut)
def usage(tenant_id: TenantId, db: DbSession, days: Annotated[int, Query(ge=1, le=366)] = 30) -> UsageOut:
    """What this account used of the studio: minutes processed, files rendered, images, animated minutes and spoken
    characters, in total and by day."""
    return UsageOut(**meter.summary(db, tenant_id, days))


@router.get("/v1/studio/capabilities")
def capabilities(tenant_id: TenantId, db: DbSession) -> dict:
    from video_studio.caption_styles import STYLES
    from video_studio.studio import animation
    from video_studio.voiceover import asr_available

    s = get_settings()
    ok, reason = (True, "") if s.studio_animation == "off" else animation.get_backend(s.studio_animation).available()
    return {
        "transcription": {
            "available": asr_available(),
            "models": list(WHISPER_MODELS),
            "default": s.studio_whisper_model or s.upload_whisper_model,
        },
        "edit_operations": list(textedit.OPS),
        "caption_styles": list(STYLES),
        "timeline_formats": list(EXPORT_TYPES),
        "transcript_formats": list(tr.FORMATS),
        "clips": {"max_count": s.studio_max_clips},
        "animation": {
            "enabled": s.studio_animation != "off",
            "backend": s.studio_animation,
            "ready": ok,
            "note": reason,
        },
        "limits": {"multipart_max_bytes": MULTIPART_MAX_BYTES, "wait_s_max": 30},
    }
