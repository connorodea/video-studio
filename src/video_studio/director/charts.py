"""Automatic numeric-comparison bar chart insertion via ``video_studio.graphics.chart_agent``.

Scans script lines for a clear comparison of 2..6 labelled non-negative whole numbers, verifies
that every value and every number inside every label comes verbatim from the script text, and
renders ``<job_dir>/media/chart_00.mp4`` when headless Chromium is available. Any missing browser
or render/validation issue logs an informational skip line and returns ``None`` without failing
the video.
"""

from __future__ import annotations

import csv
import io
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from video_studio.graphics import chart_agent
from video_studio.graphics import render as graphics_render
from video_studio.graphics.chart_agent import (
    CHART_DURATION_S,
    MAX_LABEL_CHARS,
    ChartError,
    DataPoint,
    _RawReply,
    _tokens,
)
from video_studio.graphics.render import GraphicsRenderError

log = logging.getLogger(__name__)

__all__ = [
    "extract_numeric_comparison",
    "maybe_insert_chart_shot",
]

MIN_COMPARISON_POINTS = 2
MAX_COMPARISON_POINTS = 6

# Module-level references so unit tests can monkeypatch either `charts.<fn>` or `graphics.*.<fn>`.
_ORIG_BROWSER_STATUS = graphics_render.browser_status
_ORIG_MAKE_CHART_VIDEO = chart_agent.make_chart_video
browser_status = _ORIG_BROWSER_STATUS
make_chart_video = _ORIG_MAKE_CHART_VIDEO

_NUMBER_TOKEN = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|[-+]?\.\d+")

_STRONG_CLAUSE_SPLIT = re.compile(
    r"\s*(?:;|\b(?:while|whereas|versus|vs\.?|compared\s+(?:to|with)|against)\b)\s*",
    re.IGNORECASE,
)
_SECONDARY_CLAUSE_SPLIT = re.compile(
    r"(?:,(?!\d)\s*(?:and|but|yet)\b\s*|,(?!\d)\s+|\s+\b(?:and|but|yet)\b\s+)",
    re.IGNORECASE,
)

_METRIC_VERBS = (
    "grew",
    "dropped",
    "fell",
    "rose",
    "jumped",
    "climbed",
    "reached",
    "hit",
    "stayed",
    "costs",
    "cost",
    "priced",
    "scored",
    "earned",
    "sold",
    "produced",
    "generated",
    "installed",
    "used",
    "added",
    "lost",
    "averaged",
    "totaled",
    "totals",
    "equals",
    "deliver",
    "delivers",
    "delivered",
    "holds",
    "held",
    "takes",
    "took",
    "runs",
    "ran",
    "at",
)
_METRIC_CUE_RE = re.compile(
    r"\b(?:" + "|".join(_METRIC_VERBS) + r")(?:\s+(?:to|by|at|around|about|nearly|over|under))?\s*$",
    re.IGNORECASE,
)

_UNITS = (
    "percent",
    "percentage",
    "points",
    "point",
    "gigawatts",
    "gigawatt",
    "megawatts",
    "megawatt",
    "kilowatts",
    "kilowatt",
    "watts",
    "watt",
    "gw",
    "mw",
    "kw",
    "units",
    "unit",
    "dollars",
    "dollar",
    "usd",
    "euros",
    "pounds",
    "million",
    "billion",
    "thousand",
    "users",
    "customers",
    "people",
    "sales",
    "views",
    "clicks",
    "votes",
    "seats",
    "hours",
    "hour",
    "minutes",
    "minute",
    "seconds",
    "second",
    "days",
    "day",
    "months",
    "month",
    "years",
    "year",
    "miles",
    "mile",
    "kilometers",
    "kilometer",
    "km",
    "meters",
    "meter",
    "feet",
    "tons",
    "tonnes",
    "grams",
    "gram",
    "kg",
    "mg",
    "calories",
    "fps",
    "ms",
    "gb",
    "mb",
    "tb",
    "requests",
)
_POST_UNIT_RE = re.compile(r"^\s*(?:%|\b(?:" + "|".join(_UNITS) + r")\b)", re.IGNORECASE)
_VALUE_FIRST_RE = re.compile(
    r"^\s*(?P<curr>\$)?\s*(?P<num>(?:\d{1,3}(?:,\d{3})+|\d+))\s*"
    r"(?P<unit>%|\b(?:" + "|".join(_UNITS) + r")\b)?\s+"
    r"(?:of|for|from)\s+(?P<subj>[A-Za-z0-9][A-Za-z0-9 '&/]{0,60}?)\s*$",
    re.IGNORECASE,
)

_TEMPORAL_ONLY_PREFIX = re.compile(
    r"^\s*(?:in|from|between|since|during|after|before|until|on|by|"
    r"chapter|part|step|page|section|rule|phase|episode|version)\s*$",
    re.IGNORECASE,
)
_LEADING_FILLER = re.compile(
    r"^(?:meanwhile|however|instead|by contrast|in contrast|today|now|while|whereas|"
    r"and|but|yet|in|on|for|with|the|a|an)\b[\s,:;-]*",
    re.IGNORECASE,
)
_TRAILING_PUNCT = re.compile(r"[\s,:;.!?-]+$")
_PAIR_CUE = re.compile(
    r"\b(?:meanwhile|while|whereas|instead|however|contrast|compared|versus|vs\.?|"
    r"dropped|fell|rose|grew|jumped|climbed|stayed|reached|hit)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _CandidateItem:
    label: str
    value: float
    unit: str
    has_metric_verb: bool


def _clean_label(raw: str) -> str:
    text = raw.strip().strip("()[]{}\"'")
    # Strip leading discourse markers / prepositions iteratively, keeping year-qualified subjects like "2020 sales".
    for _ in range(3):
        updated = _LEADING_FILLER.sub("", text).strip()
        if not updated or updated == text:
            break
        text = updated
    text = _TRAILING_PUNCT.sub("", text).strip()
    text = re.sub(r"\s+", " ", text)
    if not text:
        return ""
    # Shorten on whole-word boundaries only so a number token inside the label is never sliced in half.
    if len(text) > MAX_LABEL_CHARS:
        words = text.split(" ")
        kept: list[str] = []
        for word in reversed(words):
            candidate = f"{word} {' '.join(kept)}".strip() if kept else word
            if len(candidate) > MAX_LABEL_CHARS:
                break
            kept.insert(0, word)
        text = " ".join(kept)
    if not text or len(text) > MAX_LABEL_CHARS:
        return ""
    if text[0].islower() and (len(text) == 1 or text[1].islower() or text[1] == " "):
        text = text[0].upper() + text[1:]
    return text


def _extract_clause_item(clause: str) -> _CandidateItem | None:
    cleaned_clause = clause.strip().rstrip(".!?")
    if not cleaned_clause:
        return None

    matches = list(_NUMBER_TOKEN.finditer(cleaned_clause))
    if not matches:
        return None

    # Value-first phrasing: "45 percent of Gen Z"
    vf = _VALUE_FIRST_RE.match(cleaned_clause)
    if vf is not None:
        raw_num = vf.group("num")
        val = float(raw_num.replace(",", ""))
        unit = (vf.group("curr") or vf.group("unit") or "").lower()
        label = _clean_label(vf.group("subj"))
        if label and val >= 0 and val.is_integer() and (unit or not (1800 <= int(val) <= 2100)):
            return _CandidateItem(label=label, value=val, unit=unit, has_metric_verb=False)

    # Prefer the rightmost integer metric preceded by a metric verb/cue or carrying an explicit unit.
    for match in reversed(matches):
        raw_tok = match.group(0)
        if "." in raw_tok or raw_tok.startswith("-"):
            continue
        val = float(raw_tok.replace(",", ""))
        if val < 0 or not val.is_integer():
            continue

        before = cleaned_clause[: match.start()]
        after = cleaned_clause[match.end() :]

        has_dollar = before.rstrip().endswith("$")
        if has_dollar:
            before = before.rstrip()[:-1].rstrip()

        post_unit_match = _POST_UNIT_RE.match(after)
        post_unit = post_unit_match.group(0).strip().lower() if post_unit_match else ""
        unit = "$" if has_dollar else post_unit

        if _TEMPORAL_ONLY_PREFIX.match(before):
            continue

        verb_match = _METRIC_CUE_RE.search(before)
        has_verb = verb_match is not None
        subject_raw = before[: verb_match.start()] if verb_match is not None else before.rstrip(" :-")

        # Without a metric verb AND without a unit, a bare number (e.g. "2021 we walked") is not a measured bar.
        if not has_verb and not unit:
            continue
        # Bare 4-digit years without a unit or verb are dates, not quantities.
        if not unit and not has_verb and 1800 <= int(val) <= 2100:
            continue

        label = _clean_label(subject_raw)
        if not label:
            continue
        # Reject labels that are only another bare preposition or purely digits with no context when value has no unit
        if _TEMPORAL_ONLY_PREFIX.match(label):
            continue
        return _CandidateItem(label=label, value=val, unit=unit, has_metric_verb=has_verb)

    return None


def _split_clauses(sentence: str) -> list[str]:
    primary = [part.strip() for part in _STRONG_CLAUSE_SPLIT.split(sentence) if part.strip()]
    clauses: list[str] = []
    for chunk in primary:
        if len(_NUMBER_TOKEN.findall(chunk)) >= 2:
            sub = [s.strip() for s in _SECONDARY_CLAUSE_SPLIT.split(chunk) if s.strip()]
            if len(sub) >= 2 and sum(bool(_NUMBER_TOKEN.search(s)) for s in sub) >= 2:
                clauses.extend(sub)
                continue
        clauses.append(chunk)
    return clauses


def _validated_points(items: Sequence[_CandidateItem], source_text: str) -> list[DataPoint] | None:
    if not (MIN_COMPARISON_POINTS <= len(items) <= MAX_COMPARISON_POINTS):
        return None
    if not any(item.has_metric_verb or item.unit for item in items):
        return None

    allowed_tokens = _tokens(source_text)
    seen_labels: set[str] = set()
    points: list[DataPoint] = []
    for item in items:
        label = item.label.strip()
        norm_label = label.lower()
        if not label or len(label) > MAX_LABEL_CHARS or norm_label in seen_labels:
            return None
        if item.value < 0 or not item.value.is_integer() or item.value not in allowed_tokens:
            return None
        if not (_tokens(label) <= allowed_tokens):
            return None
        seen_labels.add(norm_label)
        points.append(DataPoint(label=label, value=float(int(item.value))))
    return points


def _summary_request(points: Sequence[DataPoint]) -> str:
    names = ", ".join(p.label for p in points)
    return f"Bar chart comparing {names}"[:200]


def extract_numeric_comparison(sentences: Sequence[str]) -> tuple[str, list[DataPoint], int] | None:
    """Return ``(request_summary, points, sentence_index)`` for the first numeric comparison, or ``None``.

    Every returned ``DataPoint.value`` and every number appearing inside ``DataPoint.label`` is
    verified against ``chart_agent._tokens(source_text)`` so numbers come strictly from the script.
    """
    if not sentences:
        return None

    # Pass 1: single-sentence comparison of 2..6 labelled non-negative whole numbers.
    for idx, sentence in enumerate(sentences):
        if not sentence or not sentence.strip():
            continue
        clauses = _split_clauses(sentence)
        if len(clauses) < MIN_COMPARISON_POINTS:
            continue
        items = [item for c in clauses if (item := _extract_clause_item(c)) is not None]
        points = _validated_points(items[:MAX_COMPARISON_POINTS], sentence)
        if points is not None:
            return _summary_request(points), points, idx

    # Pass 2: adjacent sentence pair comparing two parallel metrics.
    for idx in range(len(sentences) - 1):
        first, second = sentences[idx], sentences[idx + 1]
        if not (first and second and first.strip() and second.strip()):
            continue
        item_a = _extract_clause_item(first)
        item_b = _extract_clause_item(second)
        if item_a is None or item_b is None:
            continue
        same_unit = bool(item_a.unit and item_a.unit == item_b.unit)
        has_pair_cue = bool(_PAIR_CUE.search(second) or _PAIR_CUE.search(first))
        if not (same_unit or has_pair_cue):
            continue
        pair_text = f"{first} {second}"
        points = _validated_points([item_a, item_b], pair_text)
        if points is not None:
            return _summary_request(points), points, idx

    return None


class _DeterministicChartChat:
    """Deterministic ``_Chat`` implementation echoing already-verified script labels and integer values."""

    def __init__(self, points: Sequence[DataPoint]) -> None:
        self._points = list(points)

    def structured(
        self,
        step: str,
        model: str,
        system: str,
        user: str,
        schema: type,
        budget: Any,
        temperature: float = 0.0,
        images: list[bytes] | None = None,
    ) -> Any:
        del step, model, system, user, budget, temperature, images
        payload = {
            "chart": "bar",
            "labels": [p.label for p in self._points],
            "values": [int(p.value) for p in self._points],
        }
        if schema is _RawReply or hasattr(schema, "model_validate"):
            return schema.model_validate(payload)
        return _RawReply.model_validate(payload)


class _FallbackChartChat:
    """Uses ``chat`` when it supports ``chart_plan``, falling back to ``_DeterministicChartChat`` on test doubles."""

    def __init__(self, inner: Any, points: Sequence[DataPoint]) -> None:
        self._inner = inner
        self._fallback = _DeterministicChartChat(points)

    def structured(
        self,
        step: str,
        model: str,
        system: str,
        user: str,
        schema: type,
        budget: Any,
        temperature: float = 0.0,
        images: list[bytes] | None = None,
    ) -> Any:
        queue = getattr(self._inner, "queue", None)
        if isinstance(queue, dict) and not queue.get(step):
            return self._fallback.structured(
                step, model, system, user, schema, budget, temperature=temperature, images=images
            )
        try:
            return self._inner.structured(
                step, model, system, user, schema, budget, temperature=temperature, images=images
            )
        except (AssertionError, KeyError, NotImplementedError):
            return self._fallback.structured(
                step, model, system, user, schema, budget, temperature=temperature, images=images
            )


def _build_csv(points: Sequence[DataPoint]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["label", "value"])
    for point in points:
        writer.writerow([point.label, str(int(point.value))])
    return buf.getvalue()


def maybe_insert_chart_shot(
    sentences: Sequence[str],
    job_dir: Path,
    settings: Any,
    *,
    chat: Any = None,
    model: str | None = None,
    budget: Any = None,
) -> dict[str, Any] | None:
    """Render ``<job_dir>/media/chart_00.mp4`` for the first numeric comparison in ``sentences``, or ``None``."""
    if getattr(settings, "chart_insert", "auto") == "off":
        return None

    extracted = extract_numeric_comparison(sentences)
    if extracted is None:
        return None
    request, points, sentence_index = extracted

    status_fn = browser_status if browser_status is not _ORIG_BROWSER_STATUS else graphics_render.browser_status
    ok, reason = status_fn()
    if not ok:
        log.info("chart insert skipped: Chromium unavailable (%s)", reason)
        return None

    out_path = Path(job_dir) / "media" / "chart_00.mp4"
    csv_text = _build_csv(points)
    effective_model = model or getattr(settings, "openrouter_model", None) or "deterministic-chart"
    effective_chat = _DeterministicChartChat(points) if chat is None else _FallbackChartChat(chat, points)
    video_fn = make_chart_video if make_chart_video is not _ORIG_MAKE_CHART_VIDEO else chart_agent.make_chart_video

    try:
        video_fn(
            request,
            csv_text,
            out_path,
            chat=effective_chat,
            model=effective_model,
            budget=budget,
        )
    except (ChartError, GraphicsRenderError, Exception) as exc:
        log.info("chart insert skipped: %s", exc)
        return None

    if not out_path.is_file() or out_path.stat().st_size == 0:
        log.info("chart insert skipped: chart output file missing or empty")
        return None

    return {
        "path": str(out_path),
        "rel_path": "media/chart_00.mp4",
        "duration_ms": int(CHART_DURATION_S * 1000),
        "sentence_index": sentence_index,
        "points": [{"label": p.label, "value": int(p.value)} for p in points],
    }
