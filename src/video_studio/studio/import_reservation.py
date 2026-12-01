"""Durable project identity for native media imports.

The reservation and queue record are committed together. Imports created before
reservations existed keep the original worker path.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from video_studio.db import Job, JobStatus, StudioProject, Upload, UploadStatus
from video_studio.ingest import clean_filename
from video_studio.render import RenderError

RESERVATION = "reserved_project_id"


def reserve(db: Session, tenant_id: UUID, options: dict) -> StudioProject:
    name = (
        options.get("name")
        or Path(
            clean_filename(options.get("filename") or urlsplit(options["url"]).path.rsplit("/", 1)[-1] or "media")
        ).stem
    )
    # Match native case-insensitive project naming, including concurrent submissions.
    from video_studio.studio_api import _unique_name

    project = StudioProject(
        tenant_id=tenant_id, name=_unique_name(db, tenant_id, name), folder=options.get("folder", "/")
    )
    db.add(project)
    db.flush()
    return project


def attach(db: Session, job: Job, upload_id: UUID) -> StudioProject:
    """A stale attempt, deleted project, or foreign asset cannot replace the winning source."""
    active = db.scalar(
        select(Job.id)
        .where(
            Job.id == job.id,
            Job.tenant_id == job.tenant_id,
            Job.attempts == job.attempts,
            Job.status == JobStatus.RUNNING,
        )
        .with_for_update()
    )
    project = db.scalar(
        select(StudioProject)
        .where(
            StudioProject.id == UUID(job.options[RESERVATION]),
            StudioProject.tenant_id == job.tenant_id,
            StudioProject.deleted_at.is_(None),
        )
        .with_for_update()
    )
    if active is None or project is None:
        raise RenderError("the media import is no longer current")
    upload = db.scalar(
        select(Upload).where(
            Upload.id == upload_id,
            Upload.tenant_id == job.tenant_id,
            Upload.status == UploadStatus.READY,
            Upload.deleted_at.is_(None),
        )
    )
    if upload is None:
        raise RenderError("the imported source is unavailable")
    if project.upload_id is None:
        project.upload_id = upload.id
        project.duration_ms = upload.duration_ms
    return project


def attached_source(db: Session, job: Job) -> tuple[UUID, UUID, int, int] | None:
    """Recover a committed attachment when a worker restarts before writing its job result."""
    if RESERVATION not in (job.options or {}):
        return None
    row = db.execute(
        select(StudioProject.id, Upload.id, Upload.size_bytes, Upload.duration_ms)
        .join(Upload, Upload.id == StudioProject.upload_id)
        .where(
            StudioProject.id == UUID(job.options[RESERVATION]),
            StudioProject.tenant_id == job.tenant_id,
            StudioProject.deleted_at.is_(None),
            Upload.tenant_id == job.tenant_id,
            Upload.status == UploadStatus.READY,
            Upload.deleted_at.is_(None),
        )
    ).one_or_none()
    if row is None:
        return None
    return row[0], row[1], row[2], row[3] or 0
