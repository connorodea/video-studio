"""Review supplied channel metadata without changing a YouTube channel.

Provider fetching, access checks, benchmarking and AI suggestions are separate
steps. Missing data stays unknown rather than becoming a negative finding.
"""

import re
from dataclasses import dataclass

_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")


@dataclass(frozen=True)
class VideoMetadata:
    video_id: str
    title: str | None
    description: str | None
    tags: tuple[str, ...] | None
    has_end_screen: bool | None


@dataclass(frozen=True)
class AuditFinding:
    video_id: str
    field: str
    state: str


def audit_video(video: VideoMetadata) -> tuple[AuditFinding, ...]:
    """Return factual presence findings; unknown means the data was not supplied."""
    if (
        not isinstance(video, VideoMetadata)
        or not isinstance(video.video_id, str)
        or not _VIDEO_ID.fullmatch(video.video_id)
    ):
        raise ValueError("invalid video metadata")
    if any(value is not None and not isinstance(value, str) for value in (video.title, video.description)):
        raise ValueError("invalid video metadata")
    if video.tags is not None and (
        not isinstance(video.tags, tuple) or any(not isinstance(tag, str) for tag in video.tags)
    ):
        raise ValueError("invalid video metadata")
    if video.has_end_screen is not None and type(video.has_end_screen) is not bool:
        raise ValueError("invalid video metadata")
    values = (
        ("title", video.title is not None, bool(video.title and video.title.strip())),
        ("description", video.description is not None, bool(video.description and video.description.strip())),
        ("tags", video.tags is not None, bool(video.tags and any(tag.strip() for tag in video.tags))),
        ("end_screen", video.has_end_screen is not None, video.has_end_screen is True),
    )
    return tuple(
        AuditFinding(video.video_id, field, "unknown" if not known else "present" if present else "missing")
        for field, known, present in values
    )
