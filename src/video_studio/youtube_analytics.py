"""Bounded, read-only YouTube Analytics query building and response validation.

The caller must authorize the current tenant against its bound YouTube channel and
obtain the analytics scope. This module does not expose routes or infer authorization
from a channel ID. No monetary metrics are requested.
"""

import re
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from math import isfinite
from typing import Any

from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError

YT_ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
YOUTUBE_READ_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
_MAX_DAYS = 3660


class ReportKind(StrEnum):
    DAILY = "daily"
    TOP_VIDEOS = "top_videos"
    TRAFFIC_SOURCES = "traffic_sources"
    RETENTION = "retention"


@dataclass(frozen=True)
class ReportTable:
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]


class AnalyticsError(RuntimeError):
    def __init__(self, message: str, *, kind: str, retryable: bool = False):
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable


_REPORTS = {
    ReportKind.DAILY: ("day", ("views", "estimatedMinutesWatched", "averageViewDuration", "subscribersGained")),
    ReportKind.TOP_VIDEOS: ("video", ("views", "estimatedMinutesWatched", "averageViewDuration")),
    ReportKind.TRAFFIC_SOURCES: ("insightTrafficSourceType", ("views", "estimatedMinutesWatched")),
    ReportKind.RETENTION: ("elapsedVideoTimeRatio", ("audienceWatchRatio",)),
}


def report_parameters(kind: ReportKind, start: date, end: date, video_id: str | None = None) -> dict[str, Any]:
    """Return a supported Google query; account selection is always the authorized channel."""
    if not isinstance(kind, ReportKind):
        raise ValueError("unsupported report")
    if type(start) is not date or type(end) is not date or start > end or (end - start).days > _MAX_DAYS:
        raise ValueError("invalid report date range")
    if video_id is not None and (not isinstance(video_id, str) or not _VIDEO_ID.fullmatch(video_id)):
        raise ValueError("invalid video ID")
    if kind == ReportKind.RETENTION and video_id is None:
        raise ValueError("retention requires one video ID")
    if kind == ReportKind.TOP_VIDEOS and video_id is not None:
        raise ValueError("top videos cannot be filtered to one video")
    dimension, metrics = _REPORTS[kind]
    params: dict[str, Any] = {
        "ids": "channel==MINE",
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "dimensions": dimension,
        "metrics": ",".join(metrics),
    }
    if video_id is not None:
        params["filters"] = f"video=={video_id}"
    if kind == ReportKind.TOP_VIDEOS:
        params.update(maxResults=200, sort="-views")
    return params


def _number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def parse_report(kind: ReportKind, payload: object) -> ReportTable:
    """Validate columns and rows without inventing zeroes for absent data."""
    if not isinstance(kind, ReportKind):
        raise ValueError("unsupported report")
    dimension, metrics = _REPORTS[kind]
    expected = (dimension, *metrics)
    if not isinstance(payload, dict):
        raise AnalyticsError("YouTube returned an invalid report", kind="bad_response")
    headers, rows = payload.get("columnHeaders"), payload.get("rows", [])
    if (
        not isinstance(headers, list)
        or not all(isinstance(h, dict) for h in headers)
        or tuple(h.get("name") for h in headers) != expected
        or not isinstance(rows, list)
    ):
        raise AnalyticsError("YouTube returned an invalid report", kind="bad_response")
    result = []
    for row in rows:
        if not isinstance(row, list) or len(row) != len(expected):
            raise AnalyticsError("YouTube returned an invalid report", kind="bad_response")
        dimension_value = row[0]
        if kind == ReportKind.RETENTION:
            if not _number(dimension_value) or not 0 <= dimension_value <= 1:
                raise AnalyticsError("YouTube returned an invalid report", kind="bad_response")
        elif not isinstance(dimension_value, str) or not dimension_value or len(dimension_value) > 128:
            raise AnalyticsError("YouTube returned an invalid report", kind="bad_response")
        if kind == ReportKind.DAILY:
            try:
                if date.fromisoformat(dimension_value).isoformat() != dimension_value:
                    raise ValueError
            except ValueError:
                raise AnalyticsError("YouTube returned an invalid report", kind="bad_response") from None
        if kind == ReportKind.TOP_VIDEOS and not _VIDEO_ID.fullmatch(dimension_value):
            raise AnalyticsError("YouTube returned an invalid report", kind="bad_response")
        if any(value is not None and not _number(value) for value in row[1:]):
            raise AnalyticsError("YouTube returned an invalid report", kind="bad_response")
        result.append(tuple(row))
    return ReportTable(columns=expected, rows=tuple(result))


def query_report(service, kind: ReportKind, start: date, end: date, video_id: str | None = None) -> ReportTable:
    """Use the injected Google service; the caller owns tenant and credential checks."""
    params = report_parameters(kind, start, end, video_id)
    try:
        payload = service.reports().query(**params).execute(num_retries=0)
    except RefreshError:
        raise AnalyticsError("YouTube authorization needs to be renewed", kind="auth") from None
    except HttpError as exc:
        status = int(exc.resp.status)
        if status in (401, 403):
            raise AnalyticsError("YouTube denied the analytics request", kind="access") from None
        if status == 429 or 500 <= status < 600:
            raise AnalyticsError(
                "YouTube analytics is temporarily unavailable", kind="unavailable", retryable=True
            ) from None
        raise AnalyticsError("YouTube rejected the analytics request", kind="rejected") from None
    except (TimeoutError, OSError):
        raise AnalyticsError(
            "YouTube analytics is temporarily unavailable", kind="unavailable", retryable=True
        ) from None
    return parse_report(kind, payload)
