"""Preview factual findings for user-supplied video metadata."""

from typing import Annotated, Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from video_studio.api import TenantId
from video_studio.channel_audit import VideoMetadata, audit_video

router = APIRouter()


class AuditVideoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    video_id: str = Field(pattern=r"^[A-Za-z0-9_-]{11}$", min_length=11, max_length=11)
    title: str | None = Field(default=None, max_length=500)
    description: str | None = Field(default=None, max_length=5000)
    tags: list[Annotated[str, Field(max_length=500)]] | None = Field(default=None, max_length=100)
    has_end_screen: StrictBool | None = None


class AuditPreviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    videos: list[AuditVideoInput] = Field(min_length=1, max_length=25)


class AuditFindingOut(BaseModel):
    video_id: str
    field: Literal["title", "description", "tags", "end_screen"]
    state: Literal["present", "missing", "unknown"]


@router.post("/v1/channel-audits/preview", response_model=list[AuditFindingOut])
def preview_audit(body: AuditPreviewInput, response: Response, _tenant_id: TenantId) -> list[AuditFindingOut]:
    """Inspect supplied metadata; no provider access, storage, or publishing."""
    response.headers["Cache-Control"] = "no-store"
    findings = []
    for video in body.videos:
        metadata = VideoMetadata(
            video.video_id,
            video.title,
            video.description,
            tuple(video.tags) if video.tags is not None else None,
            video.has_end_screen,
        )
        findings.extend(
            AuditFindingOut(video_id=f.video_id, field=f.field, state=f.state) for f in audit_video(metadata)
        )
    return findings
