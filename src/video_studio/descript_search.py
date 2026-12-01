"""Search visible Studio projects, their current cuts, and attached source uploads."""

import heapq
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, time
from itertools import chain
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import AnyHttpUrl, BaseModel, BeforeValidator, Field
from sqlalchemy import JSON, String, case, cast, func, literal, or_, select
from sqlalchemy.orm import Session

from video_studio.api import DbSession, TenantId
from video_studio.db import StudioProject, Upload, UploadStatus
from video_studio.descript_http import DescriptRoute, error_responses, project_url
from video_studio.descript_pagination import _utc_timestamp
from video_studio.edit_ops import Edl
from video_studio.ingest import clean_filename, upload_kind
from video_studio.studio.transcript import Transcript, edited_words

router = APIRouter(route_class=DescriptRoute)
ResultType = Literal["project", "video", "image", "audio", "project_folder", "media_library_folder", "layout_pack"]
Match = Literal["name", "content", "visual"]
SUPPORTED = {"project", "video", "audio", "image"}


class ProjectHit(BaseModel):
    type: Literal["project"]
    project_id: UUID
    name: str
    updated_at: datetime
    url: AnyHttpUrl


class MediaHit(BaseModel):
    type: Literal["video", "audio", "image"]
    asset_id: UUID
    project_id: UUID
    name: str
    location: Literal["project"]
    updated_at: datetime
    url: AnyHttpUrl
    duration: float | None = None


class SearchResponse(BaseModel):
    results: list[Annotated[ProjectHit | MediaHit, Field(discriminator="type")]]


def _bound(value: str, end: bool) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Expected an ISO date or timestamp.")
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return datetime.combine(date.fromisoformat(value), time.max if end else time.min, UTC)
    if not re.search(r"(?:[Zz]|[+-][0-9]{2}:[0-9]{2})$", value):
        value += "Z"
    return _utc_timestamp(value)


def _window(stmt, column, after, before):
    if after is not None:
        stmt = stmt.where(column >= after)
    if before is not None:
        stmt = stmt.where(column <= before)
    return stmt


def _rank(needle: str, name: str) -> int:
    name = name.lower()
    if name == needle:
        return 0
    if name.startswith(needle):
        return 1
    return 2


def _projects(
    db: Session, tenant: UUID, term: str, matches: set[str], after, before
) -> Iterator[tuple[int, ProjectHit]]:
    p = StudioProject
    stmt = select(p.id, p.name, p.updated_at).where(p.tenant_id == tenant, p.deleted_at.is_(None))
    filters = [p.name.icontains(term, autoescape=True)] if "name" in matches else []
    if "content" in matches:
        # Fetch a full transcript only if an actual spoken word can contain the first search token.
        # Searching the serialized JSON also matches model IDs, timings, and object keys.
        words = p.transcript["words"]
        entries = func.json_array_elements(
            case((func.json_typeof(words) == "array", words), else_=cast(literal("[]"), JSON))
        ).table_valued("value")
        word = cast(entries.c.value.op("->>")(0), String)
        filters.append(select(1).select_from(entries).where(word.icontains(term.split()[0], autoescape=True)).exists())
        stmt = stmt.add_columns(p.transcript, p.edl)
    stmt = _window(stmt.where(or_(*filters)), p.updated_at, after, before)
    spoken_term = " ".join(term.split())
    for row in db.execute(stmt.execution_options(yield_per=64)):
        if "name" in matches and term in row.name.lower():
            rank = _rank(term, row.name)
        elif "content" in matches and row.transcript:
            words = Transcript.from_json(row.transcript).words
            if row.edl:
                words = (w for _, w in edited_words(Edl.from_json(row.edl), words))
            text = " ".join(" ".join(w.text for w in words).lower().split())
            if spoken_term not in text:
                continue
            rank = 3
        else:
            continue
        yield (
            rank,
            ProjectHit(
                type="project", project_id=row.id, name=row.name, updated_at=row.updated_at, url=project_url(row.id)
            ),
        )


def _media(db: Session, tenant: UUID, term: str, kinds: set[str], after, before) -> Iterator[tuple[int, MediaHit]]:
    p, u = StudioProject, Upload
    modified = func.coalesce(u.completed_at, u.created_at)
    stmt = (
        select(p.id, u.id.label("asset_id"), u.filename, u.duration_ms, modified.label("updated_at"))
        .join(u, u.id == p.upload_id)
        .where(
            p.tenant_id == tenant,
            p.deleted_at.is_(None),
            u.tenant_id == tenant,
            u.status == UploadStatus.READY,
            u.deleted_at.is_(None),
            u.filename.icontains(term, autoescape=True),
        )
    )
    for row in db.execute(_window(stmt, modified, after, before).execution_options(yield_per=64)):
        name = clean_filename(row.filename)
        kind = upload_kind(name)
        if kind in kinds and term in name.lower():
            yield (
                _rank(term, name),
                MediaHit(
                    type=kind,
                    location="project",
                    project_id=row.id,
                    asset_id=row.asset_id,
                    name=name,
                    updated_at=row.updated_at,
                    duration=row.duration_ms / 1000 if kind != "image" and row.duration_ms is not None else None,
                    url=f"{project_url(row.id)}?asset={row.asset_id}",
                ),
            )


@router.get("/search", operation_id="search", response_model_exclude_none=True, responses=error_responses(400, 403))
def search(
    tenant_id: TenantId,
    db: DbSession,
    query: Annotated[str, Query(min_length=1)],
    updated_after: Annotated[datetime, BeforeValidator(lambda v: _bound(v, False))] | None = None,
    updated_before: Annotated[datetime, BeforeValidator(lambda v: _bound(v, True))] | None = None,
    owner: Annotated[list[UUID] | None, Query()] = None,
    types: Annotated[list[ResultType] | None, Query(alias="type")] = None,
    match: Annotated[list[Match] | None, Query()] = None,
    sort: Literal["relevance", "newest", "oldest"] = "relevance",
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> SearchResponse:
    """Find projects by name or edited transcript and attached uploads by filename."""
    term = query.strip().lower()
    if not term or "\0" in term:
        raise HTTPException(400, "A non-empty search query is required.")
    if updated_after and updated_before and updated_after > updated_before:
        raise HTTPException(400, "The end of the search window precedes its start.")
    if owner is not None:
        raise HTTPException(400, "Filtering by user ownership is unavailable.")
    kinds = set(types or SUPPORTED)
    if kinds - SUPPORTED:
        raise HTTPException(400, "Folder and layout pack searches are unavailable.")
    matches = set(match or ["name", "content"])
    if "visual" in matches:
        if len(matches) > 1:
            raise HTTPException(400, "Visual search cannot be combined with another match kind.")
        raise HTTPException(403, "Visual search is not available for this drive.")
    if matches == {"content"} and "project" not in kinds:
        raise HTTPException(400, "Content search is available for projects only.")
    sources = []
    if "project" in kinds:
        sources.append(_projects(db, tenant_id, term, matches, updated_after, updated_before))
    if kinds - {"project"} and "name" in matches:
        sources.append(_media(db, tenant_id, term, kinds, updated_after, updated_before))

    def order(item):
        rank, hit = item
        stamp = hit.updated_at if sort == "oldest" else datetime.max.replace(tzinfo=UTC) - hit.updated_at
        return rank if sort == "relevance" else 0, stamp, hit.type, hit.project_id, getattr(hit, "asset_id", None)

    hits = heapq.nsmallest(limit, chain.from_iterable(sources), key=order)
    return SearchResponse(results=[hit for _, hit in hits])
