"""Authenticated first-party clipping activation receipts."""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict

from video_studio.api import DbSession, TenantId
from video_studio.clip_activation import ExportReceiptError, clip_activation, confirm_download
from video_studio.db import utcnow

router = APIRouter(tags=["clip activation"])


class ClipExportConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_downloaded: Literal[True]


class ClipExportReceiptOut(BaseModel):
    job_id: uuid.UUID
    links_issued_at: datetime
    download_confirmed_at: datetime


class ClipActivationOut(BaseModel):
    bundles_links_issued: int
    bundles_download_confirmed: int
    first_links_issued_at: datetime | None
    first_download_confirmed_at: datetime | None
    last_download_confirmed_at: datetime | None


@router.get("/v1/account/clip-activation", response_model=ClipActivationOut)
def account_clip_activation(tenant_id: TenantId, db: DbSession) -> dict:
    """Distinct native export milestones for the authenticated tenant."""
    return clip_activation(db, tenant_id)


@router.post("/v1/jobs/{job_id}/clip-export-confirmation", response_model=ClipExportReceiptOut)
def confirm_clip_export(job_id: uuid.UUID, body: ClipExportConfirmation, tenant_id: TenantId, db: DbSession) -> dict:
    """A client says it saved the complete bundle; this neither purges files nor affects billing."""
    try:
        receipt = confirm_download(db, tenant_id, job_id, utcnow())
        db.commit()
    except ExportReceiptError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return receipt
