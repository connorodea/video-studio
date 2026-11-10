"""Keyless YouTube autocomplete angles for scout (UPS-692), ported from YoutubeAutomation/niche_research.py.

YouTube's suggest endpoint needs no key. A suggestion's position is a popularity signal, so position drives the
demand part of the score. The ledger of recently used topics and the channel forbidden list from the original are
dropped: scout is stateless, and a forbidden list is passed in directly when needed.

Network access is isolated in `youtube_suggest`. The rest is pure.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable, Iterable

import httpx

W_DEMAND = 1.0
W_RPM = 0.6
W_SPECIFICITY = 0.3
IDEAL_WORDS_LOW = 4
IDEAL_WORDS_HIGH = 9
RPM_BOOST_CAP = 3

# Advertiser-valuable intent words: a rough proxy for RPM. Each distinct one earns a small boost, capped.
HIGH_RPM_TERMS = frozenset(
    {
        "money",
        "wealth",
        "finance",
        "financial",
        "invest",
        "investing",
        "income",
        "career",
        "success",
        "successful",
        "productivity",
        "discipline",
        "habits",
        "anxiety",
        "depression",
        "healing",
        "therapy",
        "trauma",
        "burnout",
        "stress",
        "relationship",
        "relationships",
        "marriage",
        "divorce",
        "dating",
        "love",
        "confidence",
        "self-esteem",
        "leadership",
        "business",
        "mindset",
        "purpose",
        "meaning",
        "fulfillment",
        "happiness",
        "motivation",
        "growth",
        "transform",
    }
)


def youtube_suggest(seed: str, *, fetch: Callable[[str], str] | None = None) -> list[str]:
    """YouTube autocomplete suggestions for `seed`, most popular first. Any failure gives an empty list."""
    query = urllib.parse.urlencode({"client": "firefox", "ds": "yt", "hl": "en", "q": seed})
    url = f"https://suggestqueries.google.com/complete/search?{query}"
    try:
        text = fetch(url) if fetch else _http_get(url)
        data = json.loads(text)
    except Exception:
        return []
    if not (isinstance(data, list) and len(data) >= 2 and isinstance(data[1], list)):
        return []
    return [s for s in data[1] if isinstance(s, str) and s.strip()]


def _http_get(url: str) -> str:
    response = httpx.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=10.0)
    response.raise_for_status()
    return response.text


def normalize_topic(topic: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", topic.lower())).strip()


def expand_topics(suggestions_by_seed: dict[str, list[str]]) -> list[tuple[str, int]]:
    """Flatten suggestions into (topic, best rank), deduped by normalised form. The first spelling seen is kept."""
    best: dict[str, tuple[str, int]] = {}
    for suggestions in suggestions_by_seed.values():
        valid = [s.strip() for s in suggestions if s and s.strip()]
        for rank, sug in enumerate(valid):
            key = normalize_topic(sug)
            if not key:
                continue
            if key not in best or rank < best[key][1]:
                display = best[key][0] if key in best else sug
                best[key] = (display, rank)
    return list(best.values())


def is_forbidden(topic: str, forbidden: Iterable[str]) -> bool:
    norm = normalize_topic(topic)
    for bad in forbidden:
        b = normalize_topic(bad)
        if b and re.search(rf"(?:^| ){re.escape(b)}(?: |$)", norm):
            return True
    return False


def rpm_boost(topic: str) -> int:
    words = set(normalize_topic(topic).split())
    return min(len(words & {normalize_topic(t) for t in HIGH_RPM_TERMS}), RPM_BOOST_CAP)


def specificity_score(topic: str) -> float:
    n = len(normalize_topic(topic).split())
    if IDEAL_WORDS_LOW <= n <= IDEAL_WORDS_HIGH:
        return 1.0
    if n < IDEAL_WORDS_LOW:
        return n / IDEAL_WORDS_LOW
    return max(0.0, 1.0 - (n - IDEAL_WORDS_HIGH) * 0.15)


def score_topic(topic: str, rank: int) -> float:
    demand = 1.0 / (1.0 + rank)
    rpm = rpm_boost(topic) / RPM_BOOST_CAP
    return W_DEMAND * demand + W_RPM * rpm + W_SPECIFICITY * specificity_score(topic)


def rank_topics(
    candidates: list[tuple[str, int]], forbidden: Iterable[str] = (), blocked: set[str] | frozenset = frozenset()
) -> list[tuple[str, float]]:
    """Drop forbidden and blocked (normalised) topics, then sort by score, ties alphabetically."""
    forbidden = list(forbidden)
    scored = [
        (topic, score_topic(topic, rank))
        for topic, rank in candidates
        if normalize_topic(topic) not in blocked and not is_forbidden(topic, forbidden)
    ]
    scored.sort(key=lambda ts: (-ts[1], ts[0].lower()))
    return scored


def suggest_topics(
    topic: str,
    *,
    suggest: Callable[[str], list[str]] = youtube_suggest,
    forbidden: Iterable[str] = (),
) -> list[tuple[str, float]]:
    """Ranked long-tail angles around a topic. The topic itself is the only seed, so this is one request."""
    suggestions = {topic: suggest(topic)}
    return rank_topics(expand_topics(suggestions), forbidden=forbidden)
