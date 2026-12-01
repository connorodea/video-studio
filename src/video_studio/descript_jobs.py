"""The public job lifecycle for Studio's single-file media imports."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, TypeAdapter
from sqlalchemy import String, and_, cast, func, select, tuple_

from video_studio.api import DbSession, TenantId, cancel_job
from video_studio.db import Job, JobStatus, StudioProject, Upload, UploadStatus, utcnow
from video_studio.descript_http import DescriptRoute, error_responses, project_url
from video_studio.descript_pagination import Pagination, Timestamp, decode_cursor, encode_cursor
from video_studio.studio.import_reservation import RESERVATION

router = APIRouter(route_class=DescriptRoute)
JobType = Literal["import/project_media", "import/drive_media", "agent", "publish"]
_CURSOR_DATES = TypeAdapter(tuple[Timestamp, Timestamp])


class ImportProgress(BaseModel):
    label: str
    percent: int


class ImportedMedia(BaseModel):
    status: Literal["success"] = "success"
    duration_seconds: float | None = None


class ImportSuccess(BaseModel):
    status: Literal["success"] = "success"
    media_status: dict[str, ImportedMedia]
    media_seconds_used: int


class ImportFailure(BaseModel):
    status: Literal["error"] = "error"
    error_message: str = "The media import failed."


class ImportJob(BaseModel):
    job_id: UUID
    job_type: Literal["import/project_media"] = "import/project_media"
    job_state: Literal["queued", "running", "stopped", "cancelled"]
    drive_id: UUID
    created_at: datetime
    stopped_at: datetime | None = None
    project_id: UUID
    project_url: str
    progress: ImportProgress | None = None
    result: ImportSuccess | ImportFailure | None = None


class JobPage(BaseModel):
    data: list[ImportJob]
    pagination: Pagination


def _imports(tenant_id: UUID):
    """Check the ownership of historical result references before returning linked metadata."""
    return (
        select(
            Job.id,
            Job.tenant_id,
            Job.status,
            Job.stage,
            Job.progress,
            Job.created_at,
            Job.finished_at,
            Job.result["media_ms"].label("media_ms"),
            StudioProject.id.label("project_id"),
            Upload.filename,
            Upload.duration_ms,
        )
        .join(
            StudioProject,
            and_(
                cast(StudioProject.id, String)
                == func.coalesce(Job.options[RESERVATION].as_string(), Job.result["project_id"].as_string()),
                StudioProject.tenant_id == Job.tenant_id,
                StudioProject.deleted_at.is_(None),
            ),
        )
        .outerjoin(
            Upload,
            and_(
                cast(Upload.id, String) == Job.result["upload_id"].as_string(),
                Upload.tenant_id == Job.tenant_id,
                Upload.status == UploadStatus.READY,
                Upload.deleted_at.is_(None),
                Job.status == JobStatus.SUCCEEDED,
            ),
        )
        .where(Job.tenant_id == tenant_id, Job.kind == "studio_import")
    )


def _public_job(row) -> ImportJob:
    progress = result = None
    if row.status == JobStatus.RUNNING:
        # Expose stage names only. Native details and diagnostics can include private source data.
        label = {
            "download": "Downloading media",
            "check": "Checking media",
            "transcribe": "Transcribing media",
            "speakers": "Grouping speakers",
        }.get(row.stage, "Importing media")
        progress = ImportProgress(label=label, percent=round(max(0.0, min(row.progress, 1.0)) * 100))
    elif row.status == JobStatus.SUCCEEDED:
        ms = row.media_ms if type(row.media_ms) is int and row.media_ms >= 0 else row.duration_ms
        # Some legacy rows have neither duration. Preserve their terminal state and omit the incomplete result.
        if ms is not None and ms >= 0:
            media = {row.filename: ImportedMedia(duration_seconds=ms / 1000)} if row.filename else {}
            result = ImportSuccess(media_status=media, media_seconds_used=(ms + 999) // 1000)
    elif row.status == JobStatus.FAILED:
        result = ImportFailure()
    terminal = row.status in {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}
    return ImportJob(
        job_id=row.id,
        drive_id=row.tenant_id,
        project_id=row.project_id,
        project_url=project_url(row.project_id),
        job_state="stopped" if row.status in {JobStatus.SUCCEEDED, JobStatus.FAILED} else row.status.value,
        created_at=row.created_at.astimezone(UTC),
        stopped_at=row.finished_at.astimezone(UTC) if terminal and row.finished_at else None,
        progress=progress,
        result=result,
    )


@router.get("/jobs", response_model_exclude_none=True, operation_id="listJobs", responses=error_responses(400))
def list_import_jobs(
    tenant_id: TenantId,
    db: DbSession,
    project_id: UUID | None = None,
    job_type: Annotated[JobType | None, Query(alias="type")] = None,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    created_after: Timestamp | None = None,
    created_before: Timestamp | None = None,
) -> JobPage:
    """List recent media imports, newest first. A legacy job is visible once it has an accessible project."""
    as_of = utcnow()
    filters = ["jobs-v1", tenant_id, project_id, job_type, created_after, created_before]
    scope = hashlib.sha256(json.dumps(filters, default=str).encode()).digest()
    query = _imports(tenant_id)
    if cursor is not None:
        position, job_id = decode_cursor(cursor, scope, "text")
        # The signed snapshot fixes both default bounds and the admissible lookback for all subsequent pages.
        try:
            as_of, created_at = _CURSOR_DATES.validate_python(position.split("|"))
            oldest = as_of - timedelta(days=30)
        except (ValueError, OverflowError) as exc:
            raise HTTPException(400, "Invalid pagination cursor.") from exc
    else:
        oldest = as_of - timedelta(days=30)
    since = created_after or as_of - timedelta(days=7)
    until = created_before or as_of
    if since < oldest or since >= until:
        raise HTTPException(400, "Invalid job date range. The maximum lookback is 30 days.")
    if cursor is not None:
        if not since < created_at < until:
            raise HTTPException(400, "Invalid pagination cursor.")
        query = query.where(tuple_(Job.created_at, Job.id) < (created_at, job_id))
    if job_type not in (None, "import/project_media"):
        return JobPage(data=[], pagination=Pagination())
    if project_id is not None:
        query = query.where(StudioProject.id == project_id)
    query = query.where(Job.created_at > since, Job.created_at < until)
    rows = db.execute(query.order_by(Job.created_at.desc(), Job.id.desc()).limit(limit + 1)).all()
    next_cursor = None
    if len(rows) > limit:
        rows.pop()
        last = rows[-1]
        position = f"{as_of.isoformat()}|{last.created_at.astimezone(UTC).isoformat()}"
        next_cursor = encode_cursor(scope, position, last.id)
    return JobPage(data=[_public_job(row) for row in rows], pagination=Pagination(next_cursor=next_cursor))


@router.get(
    "/jobs/{job_id}", response_model_exclude_none=True, operation_id="getJob", responses=error_responses(400, 404)
)
def get_import_job(job_id: UUID, tenant_id: TenantId, db: DbSession) -> ImportJob:
    row = db.execute(_imports(tenant_id).where(Job.id == job_id)).one_or_none()
    if row is None:
        raise HTTPException(404, "Job not found.")
    return _public_job(row)


@router.delete(
    "/jobs/{job_id}",
    status_code=204,
    operation_id="cancelJob",
    response_class=Response,
    responses=error_responses(400, 404, 409),
)
def cancel_import_job(job_id: UUID, tenant_id: TenantId, db: DbSession) -> Response:
    """Cancel a queued import immediately, or request cancellation at the worker's next stage check."""
    status = db.scalar(
        select(Job.status)
        .where(Job.id == job_id, Job.tenant_id == tenant_id, Job.kind == "studio_import")
        .with_for_update()
    )
    if status is None or db.execute(_imports(tenant_id).where(Job.id == job_id)).first() is None:
        raise HTTPException(404, "Job not found.")
    if status != JobStatus.CANCELLED:
        cancel_job(job_id, tenant_id, db)
    return Response(status_code=204)
