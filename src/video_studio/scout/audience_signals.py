"""Audience signals for scout (UPS-692), ported from YoutubeAutomation/audience_signals.py.

Top comments on competitor videos show what viewers object to, what they ask for and what landed. Every comment is
text written by a stranger. Each one is sanitised, checked for spam and duplicates, and only then used as evidence,
where it is labelled as a viewer quote and never as an instruction.

The state files and the prompt-block renderer from the original are dropped. Scout turns signals into evidence lines.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from typing import Any

from video_studio.scout import monid
from video_studio.scout.monid import MonidError

PROVIDER = "apify"
COMMENTS_ENDPOINT = "/streamers/youtube-comments-scraper"
SORT_ORDER = "TOP_COMMENTS"
DEFAULT_MAX_COMMENTS = 100
MAX_COMMENTS_CEILING = 500
WAIT_S = 120
MAX_SIGNAL_CHARS = 400
MIN_SIGNAL_CHARS = 25

_PRODUCT_NOUN = r"(?:quiz|test|book|course|method|system|program|masterclass|challenge)"
_PROMO_PATTERNS = (
    r"https?://",
    r"\bwww\.",
    r"\.com\b",
    r"\bt\.me/",
    r"\bwa\.me/",
    r"\blink in bio\b",
    r"\bcheck out (?:my|this)\b",
    r"\bdm me\b",
    r"\bmessage me\b",
    r"\bsubscribe to my\b",
    r"\bpromo code\b",
    r"\buse code\b",
    r"\bwhat ?sapp\b",
    r"\btelegram\b",
    rf"\bmy {_PRODUCT_NOUN}\b",
    r"\bmy (?:channel|page|app)\b",
    rf"\b(?:his|her|their) {_PRODUCT_NOUN}\b",
    rf"\b[A-Z][a-z]+ [A-Z][a-z]+\b(?:[^.!?]{{0,60}}){_PRODUCT_NOUN}\b",
    rf"\b{_PRODUCT_NOUN}\b(?:[^.!?]{{0,40}})\b[A-Z][a-z]+ [A-Z][a-z]+\b",
    rf"\b{_PRODUCT_NOUN} (?:may|might|will) (?:give|show|help|tell) you\b",
)
_PROMO_RE = re.compile("|".join(_PROMO_PATTERNS), re.IGNORECASE)

_OBJECTION_RE = re.compile(
    r"\b(?:ai (?:slop|voice|generated|narration)|filled with bots|unwatchable|"
    r"clickbait|too long|too slow|so boring|repetitive|stop using|"
    r"can'?t stand (?:the|this)|hate the|"
    r"i disagree\b|disagree with (?:this|the|you)|"
    r"(?:this|that|the video) is (?:not|wrong|nonsense|rubbish)|"
    r"misquot|misrepresent|not what jung|nothing to do with jung|"
    r"waste of time|unsubscrib|turn(?:ed)? (?:it|this) off)",
    re.IGNORECASE,
)

_REQUEST_RE = re.compile(
    r"\b(?:please (?:make|do|cover)|can you (?:make|do|cover)|could you (?:make|do|cover)|"
    r"would love (?:to see|a video)|do a video (?:on|about)|make (?:one|a video) (?:on|about)|"
    r"more (?:videos )?(?:on|about)|any chance you|"
    r"i'?d love to (?:see|hear)|what about a video)"
    r"|(?:\b(?:need|want|waiting for|where'?s|where is|make|do|drop)\b[^.!?]{0,25}"
    r"\bpart (?:2|two|ii)\b)"
    r"|(?:\bpart (?:2|two|ii)\b[^.!?]{0,25}(?:please|when|coming|soon|\?))",
    re.IGNORECASE,
)

_RESONANCE_RE = re.compile(
    r"\b(?:this hit|hit me|needed to hear|needed this|exactly what i|"
    r"describes me|feel seen|put into words|resonat|changed how i|"
    r"never thought of it|goosebumps|saved me)",
    re.IGNORECASE,
)


def sanitize(text) -> str:
    """Flatten a comment to one bounded line with no control or invisible characters. Still untrusted content."""
    if not isinstance(text, str):
        return ""
    cleaned = "".join(ch for ch in text if unicodedata.category(ch) not in ("Cc", "Cf"))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > MAX_SIGNAL_CHARS:
        cleaned = cleaned[:MAX_SIGNAL_CHARS].rsplit(" ", 1)[0] + "…"
    return cleaned


def fingerprint(text: str) -> str:
    """Canonical form used to spot the same comment posted from several accounts."""
    return re.sub(r"[^a-z0-9 ]+", "", (text or "").lower())[:180].strip()


def is_promotional(text: str) -> bool:
    return bool(_PROMO_RE.search(text or ""))


def classify(text: str) -> str | None:
    """'objection', 'request', 'resonance', or None. An objection wins ties: the complaint is the useful half."""
    if not text:
        return None
    if _OBJECTION_RE.search(text):
        return "objection"
    if _REQUEST_RE.search(text):
        return "request"
    if _RESONANCE_RE.search(text):
        return "resonance"
    return None


def comment_weight(comment: dict) -> float:
    """Votes plus twice the replies: a reply takes more effort than a vote."""

    def as_number(value) -> float:
        try:
            return float(value or 0)
        except (TypeError, ValueError):
            return 0.0

    return as_number(comment.get("voteCount")) + 2.0 * as_number(comment.get("replyCount"))


def clean_comments(raw: list) -> list[dict]:
    """Drop owner posts, promotion, short lines and repeats (by fingerprint), then classify the rest."""
    seen: set[str] = set()
    out: list[dict] = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict) or entry.get("authorIsChannelOwner"):
            continue
        text = sanitize(entry.get("comment"))
        if len(text) < MIN_SIGNAL_CHARS or is_promotional(text):
            continue
        key = fingerprint(text)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "text": text,
                "video_id": entry.get("videoId"),
                "votes": int(comment_weight(entry)),
                "kind": classify(text),
            }
        )
    return out


def extract_signals(comments: list[dict], limit: int = 12) -> dict[str, list[dict]]:
    """Group classified comments into objections, requests and resonance, heaviest first."""
    buckets: dict[str, list[dict]] = {"objections": [], "requests": [], "resonance": []}
    naming = {"objection": "objections", "request": "requests", "resonance": "resonance"}
    for comment in comments:
        bucket = naming.get(comment.get("kind") or "")
        if bucket:
            buckets[bucket].append(comment)
    for key, rows in buckets.items():
        rows.sort(key=lambda c: (-c["votes"], c["text"].lower()))
        buckets[key] = rows[:limit]
    return buckets


def fetch_comments(
    video_id: str, *, max_comments: int = DEFAULT_MAX_COMMENTS, call: Callable[..., Any] = monid.call
) -> list:
    """Top comments for one video. One video per call keeps the cost predictable."""
    capped = max(1, min(int(max_comments), MAX_COMMENTS_CEILING))
    output = call(
        PROVIDER,
        COMMENTS_ENDPOINT,
        body={
            "startUrls": [{"url": f"https://www.youtube.com/watch?v={video_id}"}],
            "maxComments": capped,
            "sortCommentsBy": SORT_ORDER,
        },
        wait_s=WAIT_S,
    )
    return output if isinstance(output, list) else []


def mine(
    video_ids: list[str],
    *,
    max_comments: int = DEFAULT_MAX_COMMENTS,
    provider: Callable[..., list] = fetch_comments,
) -> dict:
    """Read, clean and classify the comments of several videos. A failing video is reported and skipped."""
    raw: list = []
    errors: list[str] = []
    for video_id in video_ids:
        try:
            raw += provider(video_id, max_comments=max_comments)
        except MonidError as exc:
            errors.append(f"{video_id}: {exc}")
    cleaned = clean_comments(raw)
    return {
        "comments_fetched": len(raw),
        "comments_kept": len(cleaned),
        "untrusted": True,  # every string below was written by a stranger
        **extract_signals(cleaned),
        "errors": errors,
    }
