"""Export the current Studio cut in the public editing API's document formats."""

from __future__ import annotations

import re
import uuid
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from video_studio.api import DbSession, TenantId
from video_studio.descript_http import DescriptRoute
from video_studio.edit_ops import Edl
from video_studio.studio import transcript
from video_studio.studio.document_export import MEDIA_TYPES, render_document
from video_studio.studio_api import owned_project

router = APIRouter(route_class=DescriptRoute)
Format = Literal["txt", "markdown", "html", "rtf", "docx", "srt"]


class Timecodes(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    frequency_seconds: float | None = Field(default=None, gt=0)
    on_paragraphs: bool = False
    on_speakers: bool = False
    on_markers: bool = False
    offset_seconds: float = 0.0


class ExportTranscript(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: uuid.UUID
    composition_id: str | None = Field(default=None, min_length=1, max_length=2048)
    format: Format
    include_speaker_labels: Literal["off", "changes", "every_paragraph"] = "changes"
    include_markers: bool = False
    timecodes: Timecodes | None = None


def _select_composition(project_id: uuid.UUID, reference: str | None) -> None:
    """A Studio project has one composition, identified by the project's UUID."""
    if reference is None:
        return
    token = reference
    if "://" in reference:
        try:
            parsed = urlsplit(reference)
        except ValueError:
            raise HTTPException(400, "Invalid composition URL.") from None
        parts = parsed.path.strip("/").split("/")
        if (
            parsed.scheme != "https"
            or parsed.netloc.lower() != "web.descript.com"
            or len(parts) != 2
            or parts[0].lower() != str(project_id)
        ):
            raise HTTPException(400, "Invalid composition URL for this project.")
        token = parts[1]
    token = token.lower()
    if token == str(project_id) or (re.fullmatch(r"[0-9a-f]{5}", token) and token == project_id.hex[:5]):
        return
    raise HTTPException(400, "Unknown composition in this project.")


@router.post(
    "/export/transcript",
    response_class=Response,
    responses={
        200: {
            "content": {mime: {} for mime in MEDIA_TYPES.values()},
            "headers": {
                "Content-Disposition": {"schema": {"type": "string"}},
                "X-Composition-Id": {"schema": {"type": "string", "format": "uuid"}},
            },
        }
    },
)
def export_transcript(body: ExportTranscript, tenant_id: TenantId, db: DbSession) -> Response:
    try:
        project = owned_project(db, tenant_id, body.project_id)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        raise HTTPException(403, "No access to this project.") from None
    _select_composition(project.id, body.composition_id)
    if project.transcript is None:
        raise HTTPException(400, "Transcribe the project before exporting.")
    source = transcript.Transcript.from_json(project.transcript)
    words = source.words
    if project.edl is not None:
        words = [word for _, word in transcript.edited_words(Edl.from_json(project.edl), words)]
    timing = body.timecodes or Timecodes()
    # Studio's current word records contain neither speakers nor markers.
    try:
        content, media_type = render_document(
            words,
            body.format,
            frequency_seconds=timing.frequency_seconds,
            on_paragraphs=timing.on_paragraphs,
            offset_seconds=timing.offset_seconds,
        )
    except ValueError as exc:
        raise HTTPException(400, "Invalid timecode settings.") from exc
    suffix = "md" if body.format == "markdown" else body.format
    return Response(
        content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="transcript.{suffix}"',
            "X-Composition-Id": str(project.id),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )
