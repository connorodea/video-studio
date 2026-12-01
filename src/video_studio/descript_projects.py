"""Authenticated workspace and project detail for the Descript API 1.2 adapter."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from video_studio.api import DbSession, TenantId
from video_studio.db import Job, JobStatus, StudioProject, StudioProjectSource, Tenant, Upload, UploadStatus
from video_studio.descript_http import DescriptRoute, error_responses
from video_studio.ingest import clean_filename, upload_kind
from video_studio.studio.sources import OUTPUT_NAMES
from video_studio.studio_api import owned_project

router = APIRouter(route_class=DescriptRoute)


class DriveStatus(BaseModel):
    drive_id: UUID
    drive_name: str
    api_version: str


@router.get("/status", operation_id="getStatus", responses=error_responses())
def drive_status(tenant_id: TenantId, db: DbSession) -> DriveStatus:
    """Identify the workspace associated with this bearer key."""
    tenant = db.get_one(Tenant, tenant_id)
    return DriveStatus(drive_id=tenant.id, drive_name=tenant.name, api_version="1.2")


class MediaFile(BaseModel):
    type: Literal["audio", "video", "image", "sequence", "other"]
    duration: float | None = None


class Composition(BaseModel):
    id: UUID
    name: str
    duration: float | None = None
    media_type: str | None = None


class PublishedComposition(BaseModel):
    share_url: str
    composition_id: UUID
    access_level: Literal["public", "unlisted", "drive", "private", "password"]
    media_type: Literal["video", "audio", "audiogram"]
    published_at: datetime
    updated_at: datetime
    name: str


class ProjectDetail(BaseModel):
    id: UUID
    name: str
    drive_id: UUID
    created_at: datetime
    updated_at: datetime
    folder_path: str | None = None
    media_files: dict[str, MediaFile]
    compositions: list[Composition]
    publishes: list[PublishedComposition]


def _media_file(upload: Upload) -> MediaFile:
    kind = upload_kind(upload.filename)
    duration = upload.duration_ms / 1000 if upload.duration_ms is not None and kind != "image" else None
    return MediaFile(type=kind, duration=duration)


def _source_media(db: Session, project: StudioProject) -> dict[str, MediaFile]:
    originals = db.execute(
        select(StudioProjectSource.name, Upload)
        .outerjoin(
            Upload,
            and_(
                Upload.id == StudioProjectSource.upload_id,
                Upload.tenant_id == project.tenant_id,
                Upload.status == UploadStatus.READY,
                Upload.deleted_at.is_(None),
            ),
        )
        .where(StudioProjectSource.project_id == project.id, StudioProjectSource.pending_job_id.is_(None))
        .order_by(StudioProjectSource.name)
    ).all()
    if originals:
        return {name: _media_file(upload) for name, upload in originals if upload is not None}
    if project.upload_id is not None:
        upload = db.scalar(
            select(Upload).where(
                Upload.id == project.upload_id,
                Upload.tenant_id == project.tenant_id,
                Upload.status == UploadStatus.READY,
                Upload.deleted_at.is_(None),
            )
        )
        if upload is None:
            return {}
        return {clean_filename(upload.filename): _media_file(upload)}

    if project.source_job_id is None:
        return {}
    job = db.scalar(
        select(Job).where(
            Job.id == project.source_job_id,
            Job.tenant_id == project.tenant_id,
            Job.status == JobStatus.SUCCEEDED,
            Job.purged_at.is_(None),
        )
    )
    if job is None or not job.result:
        return {}
    if job.kind in {"video", "studio_animate"}:
        # These two pipelines always finish by verifying output.mp4.
        name = "output.mp4"
    elif job.kind in {"studio_render", "studio_revoice", "studio_cleanup"}:
        name = job.result.get("file")
    else:
        return {}
    if name not in OUTPUT_NAMES:
        return {}
    duration_ms = job.result.get("duration_ms", project.duration_ms)
    return {
        name: MediaFile(
            type="audio" if name == "output.m4a" else "video",
            duration=duration_ms / 1000 if duration_ms is not None else None,
        )
    }


@router.get(
    "/projects/{project_id}",
    response_model_exclude_none=True,
    operation_id="getProject",
    responses=error_responses(400, 404),
)
def project_detail(project_id: UUID, tenant_id: TenantId, db: DbSession) -> ProjectDetail:
    """Read this workspace's project, its source metadata and its current cut."""
    project = owned_project(db, tenant_id, project_id)
    media_files = _source_media(db, project)
    source = next(iter(media_files.values()), None)
    duration_ms = (project.edl or {}).get("duration_ms", project.duration_ms)
    composition = Composition(
        id=project.id,
        name=project.name,
        duration=duration_ms / 1000 if duration_ms is not None else None,
        media_type=source.type if source else None,
    )
    return ProjectDetail(
        id=project.id,
        name=project.name,
        drive_id=project.tenant_id,
        created_at=project.created_at.astimezone(UTC),
        updated_at=project.updated_at.astimezone(UTC),
        folder_path=project.folder.strip("/") or None,
        media_files=media_files,
        compositions=[composition],
        publishes=[],  # Social publications and temporary download URLs are not share pages.
    )
