"""Tenant-scoped export milestones, not billing or proof of media delivery."""

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from video_studio.db import ClipExportReceipt, Job, JobStatus


class ExportReceiptError(ValueError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def _lock_clip_job(db: Session, tenant_id: uuid.UUID, job_id: uuid.UUID) -> Job:
    job = db.scalar(
        select(Job)
        .where(Job.id == job_id, Job.tenant_id == tenant_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is None:
        raise ExportReceiptError(404, "job not found")
    if job.kind != "studio_clips" or job.status != JobStatus.SUCCEEDED:
        raise ExportReceiptError(409, "a successful native clip bundle is required")
    return job


def record_links_issued(
    db: Session, tenant_id: uuid.UUID, job_id: uuid.UUID, validated_result: dict, now: datetime
) -> None:
    """Called only after all declared artifacts pass the existing storage checks."""
    job = _lock_clip_job(db, tenant_id, job_id)
    if job.purged_at is not None:
        raise ExportReceiptError(410, "this job's files were deleted after the download was confirmed")
    if job.result != validated_result:
        raise ExportReceiptError(409, "clip bundle changed; request fresh links")
    if db.get(ClipExportReceipt, job_id) is None:
        db.add(ClipExportReceipt(job_id=job_id, links_issued_at=now))


def confirm_download(db: Session, tenant_id: uuid.UUID, job_id: uuid.UUID, now: datetime) -> dict:
    """Record one client acknowledgement per job; replay is non-destructive."""
    _lock_clip_job(db, tenant_id, job_id)
    receipt = db.get(ClipExportReceipt, job_id, populate_existing=True)
    if receipt is None:
        raise ExportReceiptError(409, "no clip export links have been recorded for this job")
    if receipt.download_confirmed_at is None:
        receipt.download_confirmed_at = now
    return {
        "job_id": str(job_id),
        "links_issued_at": receipt.links_issued_at,
        "download_confirmed_at": receipt.download_confirmed_at,
    }


def clip_activation(db: Session, tenant_id: uuid.UUID) -> dict:
    """Distinct observed bundles, not requests, unique viewers or verified payments."""
    row = db.execute(
        select(
            func.count(ClipExportReceipt.job_id),
            func.count(ClipExportReceipt.download_confirmed_at),
            func.min(ClipExportReceipt.links_issued_at),
            func.min(ClipExportReceipt.download_confirmed_at),
            func.max(ClipExportReceipt.download_confirmed_at),
        )
        .join(Job, Job.id == ClipExportReceipt.job_id)
        .where(Job.tenant_id == tenant_id, Job.kind == "studio_clips")
    ).one()
    return {
        "bundles_links_issued": row[0],
        "bundles_download_confirmed": row[1],
        "first_links_issued_at": row[2],
        "first_download_confirmed_at": row[3],
        "last_download_confirmed_at": row[4],
    }
