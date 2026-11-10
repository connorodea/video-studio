"""Competitor mining for scout (UPS-692): what is working in a niche right now, ranked by views per day.

Ported from YoutubeAutomation/competitor_mine.py. The channel-list and state-file parts are dropped: scout starts from a
topic, not from a channel config, and it keeps no state. The ranking is unchanged.

Views per day, not raw views: an old evergreen with two million views says little about this week. An outlier is a
video in the top decile of its own age band, selected by rank, and only if it beats its band's median. A band with
too few videos flags nothing, because its median is noise.

Data comes from Monid (YouTube search, provider `tikhub`). Everything except `fetch_search_videos` is pure.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import statistics
from collections.abc import Callable
from typing import Any

from video_studio.scout import monid

PROVIDER = "tikhub"
SEARCH_ENDPOINT = "/api/v1/youtube/web/search_video"

MIN_COHORT_FOR_OUTLIERS = 5
MIN_BUCKET_FOR_MEDIAN = 4
DEFAULT_MIN_DURATION_S = 120  # Shorts are a different format; they would inflate the median
DEFAULT_OUTLIER_PERCENTILE = 90.0
DEFAULT_MAX_AGE_DAYS = 180

AGE_BUCKETS = (
    ("0-3d", 0.0, 3.0),
    ("3-7d", 3.0, 7.0),
    ("7-30d", 7.0, 30.0),
    ("30-90d", 30.0, 90.0),
    ("90d+", 90.0, float("inf")),
)

_AGE_UNITS_DAYS = {
    "second": 1 / 86400,
    "minute": 1 / 1440,
    "hour": 1 / 24,
    "day": 1.0,
    "week": 7.0,
    "month": 30.44,
    "year": 365.25,
}


def parse_relative_age(text: str) -> float | None:
    """Days since publication from text like "12 days ago". None when unreadable; the caller drops the video."""
    if not isinstance(text, str):
        return None
    m = re.search(r"(?:^|\s)(\d+|a|an)\s+(second|minute|hour|day|week|month|year)s?\s+ago", text.strip().lower())
    if not m:
        return None
    count = 1.0 if m.group(1) in ("a", "an") else float(m.group(1))
    return count * _AGE_UNITS_DAYS[m.group(2)]


def parse_duration(text: str) -> int | None:
    """Seconds from "MM:SS" or "HH:MM:SS". None when unreadable."""
    if not isinstance(text, str):
        return None
    parts = text.strip().split(":")
    if not (2 <= len(parts) <= 3) or not all(p.isdigit() for p in parts):
        return None
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return seconds


def parse_views(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        digits = re.sub(r"[^\d]", "", value)
        return int(digits) if digits else None
    return None


def _first_present(raw: dict, keys: tuple[str, ...]):
    """The first of `keys` present in `raw`. The two YouTube endpoints spell their fields differently."""
    for key in keys:
        if key in raw and raw[key] not in (None, ""):
            return raw[key]
    return None


def normalize_video(raw: dict) -> dict | None:
    """One upstream record in our shape, or None when the id, views or age cannot be read. Age is floored at 0.1 day."""
    if not isinstance(raw, dict):
        return None
    video_id = _first_present(raw, ("video_id", "videoId"))
    views = parse_views(_first_present(raw, ("number_of_views", "view_count", "views")))
    age_days = parse_relative_age(_first_present(raw, ("published_time", "published")) or "")
    if not video_id or views is None or age_days is None:
        return None
    return {
        "video_id": video_id,
        "title": (raw.get("title") or "").strip(),
        "author": (raw.get("author") or raw.get("channel_name") or "").strip(),
        "views": views,
        "age_days": round(age_days, 2),
        "duration_s": parse_duration(_first_present(raw, ("video_length", "duration")) or ""),
        "views_per_day": round(views / max(age_days, 0.1), 1),
    }


def normalize_all(raw: list) -> tuple[list[dict], int]:
    """Usable videos and how many records were dropped. A payload-shape change shows up as drops, not as silence."""
    usable = [v for v in (normalize_video(r) for r in raw or []) if v is not None]
    return usable, len(raw or []) - len(usable)


def keep_video(video: dict, *, min_duration_s: int, max_age_days: float) -> bool:
    """Long-form and fresh. An unknown length is kept: a missing field is not evidence of a Short."""
    if video["age_days"] > max_age_days:
        return False
    duration = video.get("duration_s")
    return duration is None or duration >= min_duration_s


def dedupe(videos: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for video in videos:
        seen.setdefault(video["video_id"], video)
    return list(seen.values())


def age_bucket(age_days: float) -> str:
    for label, low, high in AGE_BUCKETS:
        if low <= age_days < high:
            return label
    return AGE_BUCKETS[-1][0]


def bucket_rates(videos: list[dict]) -> dict[str, list[float]]:
    grouped: dict[str, list[float]] = {}
    for video in videos:
        grouped.setdefault(age_bucket(float(video["age_days"])), []).append(float(video["views_per_day"]))
    return grouped


def bucket_medians(videos: list[dict]) -> dict[str, float]:
    return {
        label: statistics.median(rates)
        for label, rates in bucket_rates(videos).items()
        if len(rates) >= MIN_BUCKET_FOR_MEDIAN
    }


def percentile_rank(value: float, population: list[float]) -> float:
    """Midpoint percentile, 0-100. A value equal to the whole population scores 50."""
    if not population:
        return 0.0
    below = sum(1 for v in population if v < value)
    at_or_below = sum(1 for v in population if v <= value)
    return round(100.0 * (below + at_or_below) / (2 * len(population)), 1)


def rank_videos(videos: list[dict], *, threshold: float) -> tuple[list[dict], float]:
    """Sort by views per day and mark outliers within each age band. Returns (ranked, overall median)."""
    if not videos:
        return [], 0.0
    overall = statistics.median([v["views_per_day"] for v in videos])
    per_bucket = bucket_medians(videos)
    rates = bucket_rates(videos)
    all_rates = [v["views_per_day"] for v in videos]
    trustworthy = len(videos) >= MIN_COHORT_FOR_OUTLIERS

    share = max(0.0, min(1.0, 1.0 - threshold / 100.0))
    slots = {label: max(1, math.ceil(len(band) * share)) for label, band in rates.items()}
    seen_in_band: dict[str, int] = {}

    ranked = []
    for video in sorted(videos, key=lambda v: v["views_per_day"], reverse=True):
        bucket = age_bucket(video["age_days"])
        matched = bucket in per_bucket
        baseline = per_bucket.get(bucket, overall)
        population = rates[bucket] if matched else all_rates
        position = seen_in_band.get(bucket, 0) + 1
        seen_in_band[bucket] = position
        multiple = round(video["views_per_day"] / baseline, 2) if baseline > 0 else 0.0
        ranked.append(
            {
                **video,
                "age_bucket": bucket,
                "rank_in_band": position,
                "band_size": len(rates.get(bucket, [])),
                "baseline_views_per_day": round(baseline, 1),
                "baseline_scope": "age-matched" if matched else "cohort",
                "multiple_of_median": multiple,
                "percentile_in_band": percentile_rank(video["views_per_day"], population),
                "is_outlier": bool(
                    trustworthy and position <= slots.get(bucket, 1) and video["views_per_day"] > baseline
                ),
            }
        )
    return ranked, overall


def outlier_seeds(ranked: list[dict], limit: int = 10) -> list[str]:
    return [v["title"] for v in ranked if v["is_outlier"] and v["title"]][:limit]


def fetch_search_videos(query: str, *, call: Callable[..., Any] = monid.call) -> list[dict]:
    """This month's YouTube search results for one query, through Monid."""
    output = call(
        PROVIDER,
        SEARCH_ENDPOINT,
        query={"search_query": query, "order_by": "this_month", "language_code": "en", "country_code": "us"},
    )
    if isinstance(output, dict):
        for key in ("videos", "data", "items", "results"):
            if isinstance(output.get(key), list):
                return output[key]
        return []
    return output if isinstance(output, list) else []


def mine(
    queries: list[str],
    *,
    search_provider: Callable[[str], list] = fetch_search_videos,
    max_age_days: float = DEFAULT_MAX_AGE_DAYS,
    min_duration_s: int = DEFAULT_MIN_DURATION_S,
    percentile: float = DEFAULT_OUTLIER_PERCENTILE,
    now: dt.datetime | None = None,
) -> dict:
    """Fetch, normalise, filter and rank the search cohort. A failing query is skipped and reported, not fatal."""
    now = now or dt.datetime.now()
    normalized: list[dict] = []
    errors: list[str] = []
    for query in queries:
        try:
            batch = search_provider(query)
        except monid.MonidError as exc:
            errors.append(f"search {query!r}: {exc}")
            continue
        usable, dropped = normalize_all(batch)
        normalized.extend(usable)
        if batch and not usable:
            errors.append(
                f"search {query!r}: {dropped} record(s) returned but none were usable "
                "- the payload shape may have changed"
            )
    kept = [v for v in normalized if keep_video(v, min_duration_s=min_duration_s, max_age_days=max_age_days)]
    ranked, median = rank_videos(dedupe(kept), threshold=percentile)
    return {
        "fetched_at": now.isoformat(timespec="seconds"),
        "cohort_size": len(ranked),
        "median_views_per_day": round(median, 1),
        "videos": ranked,
        "outliers": [v for v in ranked if v["is_outlier"]],
        "errors": errors,
    }
