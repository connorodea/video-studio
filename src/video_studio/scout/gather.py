"""Evidence gathering for scout (UPS-692): the sources an idea can cite.

- Default (`deep=False`): YouTube search suggestions for the topic. Keyless, one request.
- `deep=True`: also the Monid-backed sources: this month's search results (what is working right now), search
  interest for a few topics (Google Trends, billed per call), and viewer comments on the top videos.

Each source yields Evidence items with ids and a URL, and every figure is written into the evidence text so an idea
can cite it (scout/niches.py drops any figure that is not in the sources). A source that fails adds a plain note and
the rest carry on. Nothing is invented.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field

from video_studio.scout import audience_signals, competitors, monid, niche_research, topic_demand
from video_studio.scout.evidence import Evidence

SUGGESTION_LIMIT = 6
COMPETITOR_LIMIT = 4
DEMAND_TOPICS = 3  # each measured topic is one billed Monid call (about $0.055), so keep this small
AUDIENCE_VIDEOS = 2  # comment scrapes are billed per video
AUDIENCE_LINES = 3

DEEP_UNAVAILABLE = (
    "Deep research needs the Monid tool, and it is not installed here. Install it, or set VS_MONID_BIN to where it is. "
    "Skipped the deep sources."
)


@dataclass
class GatherResult:
    evidence: list[Evidence] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _search_url(query: str) -> str:
    return "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query)


def _watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _direction(slope: float) -> str:
    if slope > 0.05:
        return "rising"
    if slope < -0.05:
        return "falling"
    return "flat"


def gather_evidence(
    topic: str,
    *,
    deep: bool = False,
    suggest: Callable[[str], list[str]] = niche_research.youtube_suggest,
    competitor_search: Callable[[str], list] = competitors.fetch_search_videos,
    demand: Callable[[list[str]], tuple[dict, list[str]]] = topic_demand.measure,
    comments: Callable[..., list] = audience_signals.fetch_comments,
) -> GatherResult:
    result = GatherResult()

    # 1. Search suggestions: free and keyless.
    suggestions: list[str] = []
    try:
        ranked = niche_research.suggest_topics(topic, suggest=suggest)
    except Exception:
        result.notes.append("YouTube suggestions could not be reached, so no search evidence was added.")
    else:
        if not ranked:
            result.notes.append("YouTube returned no search suggestions for this topic.")
        for i, (text, _score) in enumerate(ranked[:SUGGESTION_LIMIT], 1):
            suggestions.append(text)
            result.evidence.append(
                Evidence(
                    id=f"s{i}",
                    title=text,
                    url=_search_url(text),
                    text=f'People type "{text}" into YouTube search. YouTube suggests it for "{topic}".',
                )
            )

    if not deep:
        return result
    if not monid.available():
        result.notes.append(DEEP_UNAVAILABLE)
        return result

    # 2. This month's search results: which videos are working right now.
    mined = competitors.mine([topic], search_provider=competitor_search)
    result.notes += [f"Competitor search: {err}" for err in mined["errors"]]
    top = mined["videos"][:COMPETITOR_LIMIT]
    for i, video in enumerate(top, 1):
        if video["baseline_scope"] == "age-matched":
            scope = f"the typical video from the same {video['age_bucket']} age band"
        else:
            scope = "the median of these search results"
        result.evidence.append(
            Evidence(
                id=f"c{i}",
                title=video["title"],
                url=_watch_url(video["video_id"]),
                text=(
                    f"{video['author']} posted it {video['age_days']:.0f} days ago: {video['views']:,} views, "
                    f"{video['views_per_day']:,.0f} views a day, {video['multiple_of_median']:.1f}x {scope}."
                ),
            )
        )

    # 3. Search interest for the topic and its best suggestions.
    topics_to_measure = [topic, *suggestions][:DEMAND_TOPICS]
    measured, demand_errors = demand(topics_to_measure)
    result.notes += [f"Search interest: {err}" for err in demand_errors]
    for i, term in enumerate(topics_to_measure, 1):
        got = measured.get(term)
        if not got:
            continue
        result.evidence.append(
            Evidence(
                id=f"d{i}",
                title=f"Search interest: {term}",
                url="https://trends.google.com/trends/explore?q=" + urllib.parse.quote_plus(term),
                text=(
                    f'Google Trends for "{term}": interest {got["demand"]:.0f} out of 100 over the recent stretch, '
                    f"{_direction(got['slope'])} ({got['slope']:+.2f})."
                ),
            )
        )

    # 4. What viewers of the top videos ask for, object to, or enjoy.
    if top:
        titles = {v["video_id"]: v["title"] for v in top}
        signals = audience_signals.mine([v["video_id"] for v in top[:AUDIENCE_VIDEOS]], provider=comments)
        result.notes += [f"Viewer comments: {err}" for err in signals["errors"]]
        picked = (signals["requests"] + signals["objections"] + signals["resonance"])[:AUDIENCE_LINES]
        for i, row in enumerate(picked, 1):
            video_title = titles.get(row.get("video_id"), "a competitor video")
            result.evidence.append(
                Evidence(
                    id=f"a{i}",
                    title=f'Viewer comment on "{video_title}"',
                    url=_watch_url(row["video_id"]) if row.get("video_id") else "",
                    text=row["text"],
                )
            )
    return result
