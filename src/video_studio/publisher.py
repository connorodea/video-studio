"""The common interface for publishing a finished video to a platform other than YouTube (UPS-683).

A publisher takes a video file and a title and returns the platform's own id for the post; ``status`` then reports
whether the platform finished processing it. Adapters are built with a short-lived access token that the caller
opened from tenant-scoped storage (``platform_connections``). An adapter never reads the database itself and never
logs or returns the token.

``PublishError`` has the same fields as ``youtube.PublishError``: ``kind``, ``retryable`` and ``outcome_unknown``.
``outcome_unknown`` means the platform may already hold the post, so a retry could create a duplicate.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

# Platforms with an adapter. A tenant can only store a credential for one of these.
PLATFORMS = frozenset({"tiktok"})


class PublishError(Exception):
    """A publish step that failed. ``kind`` is one of ``missing_file``, ``auth``, ``rate_limited``, ``network``,
    ``rejected``, ``bad_response`` or ``unsupported_platform``."""

    def __init__(self, message: str, retryable: bool = False, kind: str = "rejected", outcome_unknown: bool = False):
        super().__init__(message)
        self.retryable = retryable
        self.kind = kind
        self.outcome_unknown = outcome_unknown


@dataclass(frozen=True)
class PublishStatus:
    """``state`` is ``processing``, ``published`` or ``failed``; ``reason`` is a short platform code for a failure."""

    state: str
    reason: str | None = None


@runtime_checkable
class Publisher(Protocol):
    platform: str

    def publish(
        self, video_path: Path, *, title: str, privacy: str, on_progress: Callable[[float], None] | None = None
    ) -> str:
        """Upload ``video_path`` and return the platform's id for the post."""
        ...

    def status(self, publish_id: str) -> PublishStatus:
        """Where the platform has got to with a post returned by ``publish``."""
        ...


def publisher_for(platform: str, access_token: str, **kwargs) -> Publisher:
    if platform == "tiktok":
        from video_studio.tiktok import TikTokPublisher

        return TikTokPublisher(access_token, **kwargs)
    raise PublishError(f"unsupported publishing platform {platform!r}", kind="unsupported_platform")
