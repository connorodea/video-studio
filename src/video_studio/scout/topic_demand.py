"""Measured search demand and direction for scout topics (UPS-692), ported from YoutubeAutomation/topic_demand.py.

Autocomplete position is only a proxy for popularity. Google Trends, through Monid (provider `api.kadec0.xyz`), says
how much people search a topic and which way it is moving. Each call is billed, so scout measures only a few topics
per run (see gather.DEMAND_TOPICS).

The trailing partial bucket is excluded. It covers part of a period and always reads low, which would make every
topic look like it is declining.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from video_studio.scout import monid
from video_studio.scout.monid import MonidError

PROVIDER = "api.kadec0.xyz"
TREND_ENDPOINT = "/v1/trend"
DEFAULT_GEO = "US"
DEFAULT_TIMEFRAME = "past_12_months"
WAIT_S = 45

DEMAND_WINDOW = 8
SLOPE_WINDOW = 12
W_DEMAND = 1.2
W_SLOPE = 0.5


def fetch_trend(
    keyword: str,
    *,
    geo: str = DEFAULT_GEO,
    timeframe: str = DEFAULT_TIMEFRAME,
    call: Callable[..., Any] = monid.call,
) -> dict:
    output = call(
        PROVIDER, TREND_ENDPOINT, query={"keyword": keyword, "geo": geo, "timeframe": timeframe}, wait_s=WAIT_S
    )
    return first_item(output)


def first_item(output) -> dict:
    if isinstance(output, dict):
        items = output.get("items")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return items[0]
        if "series" in output:
            return output
    return {}


def series_values(item: dict, *, include_partial: bool = False) -> list[float]:
    series = (item or {}).get("series")
    if not isinstance(series, list):
        return []
    values: list[float] = []
    for point in series:
        if not isinstance(point, dict):
            continue
        if point.get("partial") and not include_partial:
            continue
        try:
            values.append(float(point["value"]))
        except (KeyError, TypeError, ValueError):
            continue
    return values


def demand_score(values: list[float], window: int = DEMAND_WINDOW) -> float:
    """Mean of the last `window` complete buckets, 0-100. Zero when there is no data."""
    if not values:
        return 0.0
    tail = values[-window:]
    return sum(tail) / len(tail)


def trend_slope(values: list[float], window: int = SLOPE_WINDOW) -> float:
    """Least-squares change across the window, relative to its mean, clamped to [-1, 1].

    Unknown direction (fewer than two points, or an all-zero series) is 0.0, which reads as neutral, never as decline.
    """
    tail = values[-window:]
    n = len(tail)
    if n < 2:
        return 0.0
    mean_x = (n - 1) / 2
    mean_y = sum(tail) / n
    if mean_y <= 0:
        return 0.0
    denominator = sum((i - mean_x) ** 2 for i in range(n))
    numerator = sum((i - mean_x) * (y - mean_y) for i, y in enumerate(tail))
    change_over_window = (numerator / denominator) * (n - 1)
    return max(-1.0, min(1.0, change_over_window / mean_y))


def metrics(item: dict) -> dict:
    values = series_values(item)
    return {
        "demand": round(demand_score(values), 1),
        "slope": round(trend_slope(values), 3),
        "buckets": len(values),
        "granularity": (item or {}).get("granularity"),
    }


def blend_score(base: float, measured: dict | None, w_demand: float = W_DEMAND, w_slope: float = W_SLOPE) -> float:
    """Free score plus measured demand and direction. An unmeasured topic keeps its base score, neither up nor down."""
    if not measured:
        return base
    demand = max(0.0, min(100.0, float(measured.get("demand") or 0.0))) / 100.0
    slope = max(-1.0, min(1.0, float(measured.get("slope") or 0.0)))
    return base + w_demand * demand + w_slope * slope


def measure(
    topics: list[str],
    *,
    geo: str = DEFAULT_GEO,
    timeframe: str = DEFAULT_TIMEFRAME,
    provider: Callable[..., dict] = fetch_trend,
) -> tuple[dict[str, dict], list[str]]:
    """Measure each topic. Returns ({topic: metrics}, errors). An unmeasurable topic is absent, not zero."""
    measured: dict[str, dict] = {}
    errors: list[str] = []
    for topic in topics:
        try:
            item = provider(topic, geo=geo, timeframe=timeframe)
        except MonidError as exc:
            errors.append(f"{topic!r}: {exc}")
            continue
        got = metrics(item)
        if got["buckets"]:
            measured[topic] = got
        else:
            errors.append(f"{topic!r}: trend series was empty")
    return measured, errors
