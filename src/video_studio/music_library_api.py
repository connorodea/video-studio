"""Copyright-free background music library HTTP API (`/v1/music/library/*`).

Routes (all require tenant auth via `TenantId`):
  POST   /v1/music/library/tracks               Download, normalize to 48 kHz, measure, and index a track
  GET    /v1/music/library/tracks               List indexed copyright-free tracks (filter by mood/license/q)
  DELETE /v1/music/library/tracks/{track_id}    Remove a track record from index.json (optional delete_audio)
  POST   /v1/music/library/verify               Verify integrity, 48 kHz format, and license compliance
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from video_studio import music_library as ml
from video_studio.api import TenantId
from video_studio.config import get_settings

router = APIRouter()


class MusicLibraryAddIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_url: str = Field(min_length=1, max_length=2048)
    license_id: str = Field(min_length=1, max_length=120)
    attribution: str = Field(default="", max_length=1000)
    mood: list[str] = Field(default_factory=list)
    title: str | None = Field(default=None, max_length=240)
    channel: str | None = Field(default=None, max_length=240)
    license_url: str = Field(default="", max_length=2048)
    license_text: str = Field(default="", max_length=2000)
    content_id_risk: str = Field(default="", max_length=500)
    bpm: float | None = Field(default=None, ge=30.0, le=240.0)


class MusicLibraryTrackOut(BaseModel):
    id: str
    source_url: str
    title: str
    channel: str
    license_id: str
    license_text: str
    license_url: str
    attribution: str
    attribution_required: bool
    mood: list[str]
    bpm: float
    duration_s: float
    loudness_lufs: float | None
    true_peak_dbtp: float | None
    sample_rate: int
    channels: int
    audio_file: str
    sha256: str
    size_bytes: int
    content_id_risk: str
    downloader: str
    added_at: str


class MusicLibraryRemoveOut(BaseModel):
    removed: bool
    track_id: str
    title: str
    audio_deleted: bool
    remaining_tracks: int


class MusicLibraryVerifyItemOut(BaseModel):
    id: str
    title: str
    license_id: str
    audio_file: str
    ok: bool
    problems: list[str]


class MusicLibraryVerifyOut(BaseModel):
    ok: bool
    library_dir: str
    total_tracks: int
    valid_tracks: int
    invalid_tracks: int
    tracks: list[MusicLibraryVerifyItemOut]


@router.post(
    "/v1/music/library/tracks",
    status_code=status.HTTP_201_CREATED,
    response_model=MusicLibraryTrackOut,
)
async def add_music_library_track(
    body: MusicLibraryAddIn,
    tenant_id: TenantId,
) -> MusicLibraryTrackOut:
    """Download, normalize to 48 kHz, measure loudness/BPM/duration, and index a copyright-free track."""
    del tenant_id
    settings = get_settings()
    lib_dir = ml.resolve_library_dir(settings)
    try:
        record = await run_in_threadpool(
            ml.add_track,
            lib_dir,
            body.source_url,
            license_id=body.license_id,
            attribution=body.attribution,
            mood=body.mood,
            title=body.title,
            channel=body.channel,
            license_url=body.license_url,
            license_text=body.license_text,
            content_id_risk=body.content_id_risk,
            bpm=body.bpm,
        )
    except ml.MusicLibraryValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except ml.MusicLibraryError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return MusicLibraryTrackOut.model_validate(record.to_dict())


@router.get("/v1/music/library/tracks", response_model=list[MusicLibraryTrackOut])
def list_music_library_tracks(
    tenant_id: TenantId,
    mood: Annotated[str | None, Query(description="Filter by mood tag(s)")] = None,
    license_id: Annotated[str | None, Query(description="Filter by license id")] = None,
    q: Annotated[str | None, Query(description="Filter by title, channel, mood, or attribution")] = None,
) -> list[MusicLibraryTrackOut]:
    """List indexed copyright-free tracks in `VS_MUSIC_LIBRARY_DIR`."""
    del tenant_id
    settings = get_settings()
    lib_dir = ml.resolve_library_dir(settings)
    tracks = ml.list_tracks(lib_dir, mood=mood, license_id=license_id, q=q)
    return [MusicLibraryTrackOut.model_validate(t.to_dict()) for t in tracks]


@router.delete("/v1/music/library/tracks/{track_id}", response_model=MusicLibraryRemoveOut)
def remove_music_library_track(
    track_id: str,
    tenant_id: TenantId,
    delete_audio: Annotated[bool, Query(description="Also remove stored audio bytes from disk")] = False,
) -> MusicLibraryRemoveOut:
    """Remove a track record from the music library index."""
    del tenant_id
    settings = get_settings()
    lib_dir = ml.resolve_library_dir(settings)
    try:
        result = ml.remove_from_index(lib_dir, track_id, delete_audio=delete_audio)
    except ml.MusicLibraryNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return MusicLibraryRemoveOut.model_validate(result)


@router.post("/v1/music/library/verify", response_model=MusicLibraryVerifyOut)
async def verify_music_library_route(
    tenant_id: TenantId,
    track_id: Annotated[str | None, Query(description="Verify a single track id")] = None,
) -> MusicLibraryVerifyOut:
    """Verify every track (or one track) in `VS_MUSIC_LIBRARY_DIR`."""
    del tenant_id
    settings = get_settings()
    lib_dir = ml.resolve_library_dir(settings)
    try:
        report: dict[str, Any] = await run_in_threadpool(ml.verify_library, lib_dir, track_id=track_id)
    except ml.MusicLibraryNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return MusicLibraryVerifyOut.model_validate(report)
