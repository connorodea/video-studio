"""Unit economics per production: cost per completed video and per usable minute, joined to authorized revenue
and post-publication platform metrics (VS-15-012).

Implements spec section 6 (`docs/product/AIVIDIO_CONTENT_ENGINE.md`) and unblocks the P1 feedback-loop slice in
`docs/agent/AIVIDIO_NATIVE_PRODUCTION_PROMPT.md` section 7:
- Total cost per published production is the exact microdollar sum of recorded `job`, `provider`, and `llm` costs,
  with every line item explicitly flagged as `estimated` or `reconciled`.
- `cost_per_completed_video_usd` and `cost_per_usable_minute_usd` are always stored alongside their denominators.
- Usable minutes equal the delivered MP4's measured duration less merged defect intervals recorded by the final QA
  gate; a production with no final QA record has `qa_status="missing"` and NO usable-minute value (`None`).
- Revenue is stored ONLY when an authenticated analytics source returns it; otherwise `revenue_status="unavailable"`
  with `revenue_usd=None`. Estimated, inferred, or RPM/CPM-derived revenue is rejected.
- Cost, format, and platform metrics join on `production_id` (`Job.id`) and `publication_receipt_id`
  (`Publication.id`). Live metric pulls stay behind VS-12-007 authorization.
- Strict tenant isolation: cross-tenant lookups and references raise `UnitEconomicsNotFoundError` (HTTP 404).
"""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from video_studio.agent.budget import MICROS
from video_studio.config import Settings
from video_studio.db import (
    AgentAction,
    AgentLedgerEntry,
    ChannelProfile,
    DirectorRun,
    Job,
    JobStatus,
    PostMetricSnapshot,
    ProductionUnitEconomicsRow,
    Publication,
    PublicationState,
    RetentionTimelineSnapshotRow,
    YouTubeVideoAnalytics,
    utcnow,
)
from video_studio.director.measure import MAX_BLACK_S, MAX_FROZEN_S, NARRATION_SILENCE_S
from video_studio.storage import job_dir

SCHEMA_VERSION = "unit_economics.v1"

CostCategory = Literal["job", "provider", "llm"]
CostItemStatus = Literal["estimated", "reconciled"]
AggregateCostStatus = Literal["reconciled", "estimated", "mixed"]
QAStatus = Literal["verified", "missing"]
RevenueStatus = Literal["available", "unavailable"]

COST_CATEGORIES: tuple[str, ...] = ("job", "provider", "llm")
COST_ITEM_STATUSES: tuple[str, ...] = ("estimated", "reconciled")
AGGREGATE_COST_STATUSES: tuple[str, ...] = ("reconciled", "estimated", "mixed")
QA_STATUSES: tuple[str, ...] = ("verified", "missing")
REVENUE_STATUSES: tuple[str, ...] = ("available", "unavailable")

_LLM_PROVIDER_NAMES = frozenset({"anthropic", "openai", "openrouter", "google_genai", "gemini", "claude"})
_NON_LLM_OP_PREFIXES = ("image", "video", "tts", "audio", "music", "avatar", "voice", "sfx", "lipsync")
_FORBIDDEN_REVENUE_FIELDS = frozenset(
    {
        "rpm",
        "cpm",
        "estimated_revenue",
        "estimated_revenue_usd",
        "inferred_revenue",
        "inferred_revenue_usd",
        "projected_revenue_usd",
        "forecast_revenue_usd",
        "estimated",
        "inferred",
    }
)
_FORBIDDEN_REVENUE_SOURCE_TOKENS = (
    "estimate",
    "estimated",
    "infer",
    "inferred",
    "forecast",
    "predict",
    "heuristic",
    "rpm",
    "cpm",
    "synthetic_estimate",
)


class UnitEconomicsError(Exception):
    """Base error for unit economics computation and persistence."""


class UnitEconomicsValidationError(UnitEconomicsError, ValueError):
    """Invalid cost, QA, revenue, or join input (maps to HTTP 422)."""


class UnitEconomicsNotFoundError(UnitEconomicsError, LookupError):
    """Requested resource does not exist or belongs to another tenant (maps to HTTP 404)."""


def metric_definitions_snapshot() -> dict[str, dict[str, Any]]:
    """Canonical definitions, units, and invariants for stored unit-economics metrics."""
    return {
        "total_cost_usd": {
            "unit": "USD",
            "formula": "job_cost_usd + provider_cost_usd + llm_cost_usd",
            "precision": "integer_microdollars (1e-6 USD)",
            "description": "Exact sum of recorded job, provider, and LLM costs, each flagged estimated or reconciled.",
        },
        "cost_per_completed_video_usd": {
            "unit": "USD/video",
            "formula": "total_cost_usd / completed_videos_denominator",
            "null_when": "completed_videos_denominator == 0",
            "description": "Production unit cost per completed delivered video, stored with its denominator.",
        },
        "usable_minutes_denominator": {
            "unit": "minutes",
            "formula": "max(0, measured_duration_s - merged_defect_duration_s) / 60",
            "null_when": "qa_status == 'missing' (no final QA gate record)",
            "description": "Measured MP4 duration less merged defect intervals recorded by the final QA gate.",
        },
        "cost_per_usable_minute_usd": {
            "unit": "USD/minute",
            "formula": "total_cost_usd / usable_minutes_denominator",
            "null_when": "qa_status == 'missing' or usable_minutes_denominator <= 0",
            "description": "Production unit cost per QA-verified usable minute, stored with its denominator.",
        },
        "revenue_usd": {
            "unit": "USD",
            "policy": "authenticated_analytics_source_only",
            "null_when": "revenue_status == 'unavailable'",
            "description": (
                "Authorized revenue returned by an authenticated analytics source; never estimated or inferred."
            ),
        },
        "feedback_loop_complete": {
            "unit": "boolean",
            "join_keys": ["production_id", "publication_receipt_id"],
            "description": (
                "True when production cost, video format, authorized publication receipt, and platform metrics "
                "are joined on (production_id, publication_receipt_id)."
            ),
        },
    }


def _to_micros(amount_usd: float | int | Decimal | str, *, field_name: str = "amount_usd") -> int:
    if isinstance(amount_usd, bool):
        raise UnitEconomicsValidationError(f"{field_name} must be numeric, not boolean")
    if isinstance(amount_usd, float) and (math.isnan(amount_usd) or math.isinf(amount_usd)):
        raise UnitEconomicsValidationError(f"{field_name} must be finite")
    try:
        dec = amount_usd if isinstance(amount_usd, Decimal) else Decimal(str(amount_usd))
    except (InvalidOperation, ValueError) as exc:
        raise UnitEconomicsValidationError(f"invalid {field_name}: {amount_usd!r}") from exc
    if not dec.is_finite() or dec < 0:
        raise UnitEconomicsValidationError(f"{field_name} must be finite and non-negative")
    return int((dec * MICROS).to_integral_value(rounding=ROUND_HALF_UP))


def _micros_to_usd(micros: int) -> float:
    return round(micros / MICROS, 6)


def _finite_nonneg_float(value: Any, *, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise UnitEconomicsValidationError(f"{field_name} must be a finite non-negative number")
    out = float(value)
    if not math.isfinite(out) or out < 0:
        raise UnitEconomicsValidationError(f"{field_name} must be finite and non-negative")
    return out


def _finite_pos_float(value: Any, *, field_name: str) -> float:
    out = _finite_nonneg_float(value, field_name=field_name)
    if out <= 0:
        raise UnitEconomicsValidationError(f"{field_name} must be > 0")
    return out


def _parse_iso_datetime(value: Any, *, field_name: str) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise UnitEconomicsValidationError(f"{field_name} must be a valid ISO-8601 datetime") from exc
    else:
        raise UnitEconomicsValidationError(f"{field_name} must be a timezone-aware ISO-8601 datetime")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise UnitEconomicsValidationError(f"{field_name} must be timezone-aware")
    return dt.astimezone(UTC)


def _parse_iso_date(value: Any, *, field_name: str) -> date | None:
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip())
        except ValueError as exc:
            raise UnitEconomicsValidationError(f"{field_name} must be YYYY-MM-DD") from exc
    raise UnitEconomicsValidationError(f"{field_name} must be YYYY-MM-DD")


@dataclass(frozen=True)
class CostLineItem:
    category: CostCategory
    source: str
    status: CostItemStatus
    amount_micros: int
    provider: str | None = None
    model: str | None = None
    reference_id: str | None = None
    note: str | None = None

    @property
    def amount_usd(self) -> float:
        return _micros_to_usd(self.amount_micros)

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "source": self.source,
            "status": self.status,
            "amount_micros": self.amount_micros,
            "amount_usd": self.amount_usd,
            "provider": self.provider,
            "model": self.model,
            "reference_id": self.reference_id,
            "note": self.note,
        }


@dataclass(frozen=True)
class CategoryCostTotals:
    category: CostCategory
    total_micros: int
    reconciled_micros: int
    estimated_micros: int
    status: AggregateCostStatus
    item_count: int
    reconciled_count: int
    estimated_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "total_usd": _micros_to_usd(self.total_micros),
            "reconciled_usd": _micros_to_usd(self.reconciled_micros),
            "estimated_usd": _micros_to_usd(self.estimated_micros),
            "total_micros": self.total_micros,
            "reconciled_micros": self.reconciled_micros,
            "estimated_micros": self.estimated_micros,
            "status": self.status,
            "item_count": self.item_count,
            "reconciled_count": self.reconciled_count,
            "estimated_count": self.estimated_count,
        }


@dataclass(frozen=True)
class CostBreakdown:
    job: CategoryCostTotals
    provider: CategoryCostTotals
    llm: CategoryCostTotals
    total_micros: int
    reconciled_micros: int
    estimated_micros: int
    status: AggregateCostStatus
    items: tuple[CostLineItem, ...]

    @property
    def total_usd(self) -> float:
        return _micros_to_usd(self.total_micros)

    @property
    def reconciled_usd(self) -> float:
        return _micros_to_usd(self.reconciled_micros)

    @property
    def estimated_usd(self) -> float:
        return _micros_to_usd(self.estimated_micros)


@dataclass(frozen=True)
class QAMeasurement:
    qa_status: QAStatus
    measured_duration_s: float | None
    defect_duration_s: float | None
    usable_duration_s: float | None
    usable_minutes: float | None
    defect_spans: tuple[dict[str, Any], ...]
    qa_record: dict[str, Any] | None


@dataclass(frozen=True)
class RevenueRecord:
    status: RevenueStatus
    authenticated: bool
    revenue_micros: int | None
    revenue_usd: float | None
    currency: str | None
    source: str | None
    retrieved_at: datetime | None
    period_start: date | None
    period_end: date | None


def parse_cost_item(raw: Mapping[str, Any]) -> CostLineItem:
    """Validate and normalize one recorded cost line item."""
    if not isinstance(raw, Mapping):
        raise UnitEconomicsValidationError("each cost item must be an object")
    category = str(raw.get("category") or "").strip().lower()
    if category not in COST_CATEGORIES:
        raise UnitEconomicsValidationError(
            f"cost item category must be one of {', '.join(COST_CATEGORIES)}; got {raw.get('category')!r}"
        )
    status = str(raw.get("status") or "").strip().lower()
    if status not in COST_ITEM_STATUSES:
        raise UnitEconomicsValidationError(
            f"cost item status must be 'estimated' or 'reconciled'; got {raw.get('status')!r}"
        )
    if "amount_micros" in raw and raw["amount_micros"] is not None:
        raw_micros = raw["amount_micros"]
        if isinstance(raw_micros, bool) or not isinstance(raw_micros, int) or raw_micros < 0:
            raise UnitEconomicsValidationError("cost item amount_micros must be a non-negative integer")
        amount_micros = raw_micros
    elif "amount_usd" in raw and raw["amount_usd"] is not None:
        amount_micros = _to_micros(raw["amount_usd"], field_name="cost item amount_usd")
    else:
        raise UnitEconomicsValidationError("cost item requires amount_usd or amount_micros")
    source = str(raw.get("source") or "recorded").strip() or "recorded"
    provider = str(raw["provider"]).strip() if raw.get("provider") is not None else None
    model = str(raw["model"]).strip() if raw.get("model") is not None else None
    reference_id = str(raw["reference_id"]).strip() if raw.get("reference_id") is not None else None
    note = str(raw["note"]).strip() if raw.get("note") is not None else None
    return CostLineItem(
        category=category,  # type: ignore[arg-type]
        source=source[:64],
        status=status,  # type: ignore[arg-type]
        amount_micros=amount_micros,
        provider=provider[:64] if provider else None,
        model=model[:128] if model else None,
        reference_id=reference_id[:160] if reference_id else None,
        note=note[:240] if note else None,
    )


def _aggregate_status(reconciled_count: int, estimated_count: int) -> AggregateCostStatus:
    if estimated_count == 0:
        return "reconciled"
    if reconciled_count == 0:
        return "estimated"
    return "mixed"


def aggregate_costs(items: Sequence[CostLineItem | Mapping[str, Any]]) -> CostBreakdown:
    """Sum job, provider, and LLM cost items in exact integer microdollars, preserving estimated/reconciled flags."""
    parsed = tuple(item if isinstance(item, CostLineItem) else parse_cost_item(item) for item in items)
    by_cat: dict[str, CategoryCostTotals] = {}
    for cat in COST_CATEGORIES:
        cat_items = [i for i in parsed if i.category == cat]
        rec_items = [i for i in cat_items if i.status == "reconciled"]
        est_items = [i for i in cat_items if i.status == "estimated"]
        rec_micros = sum(i.amount_micros for i in rec_items)
        est_micros = sum(i.amount_micros for i in est_items)
        by_cat[cat] = CategoryCostTotals(
            category=cat,  # type: ignore[arg-type]
            total_micros=rec_micros + est_micros,
            reconciled_micros=rec_micros,
            estimated_micros=est_micros,
            status=_aggregate_status(len(rec_items), len(est_items)),
            item_count=len(cat_items),
            reconciled_count=len(rec_items),
            estimated_count=len(est_items),
        )
    job_t = by_cat["job"]
    prov_t = by_cat["provider"]
    llm_t = by_cat["llm"]
    total_rec_count = job_t.reconciled_count + prov_t.reconciled_count + llm_t.reconciled_count
    total_est_count = job_t.estimated_count + prov_t.estimated_count + llm_t.estimated_count
    reconciled_micros = job_t.reconciled_micros + prov_t.reconciled_micros + llm_t.reconciled_micros
    estimated_micros = job_t.estimated_micros + prov_t.estimated_micros + llm_t.estimated_micros
    return CostBreakdown(
        job=job_t,
        provider=prov_t,
        llm=llm_t,
        total_micros=reconciled_micros + estimated_micros,
        reconciled_micros=reconciled_micros,
        estimated_micros=estimated_micros,
        status=_aggregate_status(total_rec_count, total_est_count),
        items=parsed,
    )


def _merge_intervals(intervals: Sequence[tuple[float, float]], *, max_end: float) -> list[tuple[float, float]]:
    clamped: list[tuple[float, float]] = []
    for start, end in intervals:
        s = max(0.0, min(max_end, start))
        e = max(0.0, min(max_end, end))
        if e > s:
            clamped.append((s, e))
    if not clamped:
        return []
    clamped.sort(key=lambda pair: (pair[0], pair[1]))
    merged: list[tuple[float, float]] = [clamped[0]]
    for start, end in clamped[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e + 1e-9:
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))
    return merged


def _parse_stretch_list(
    raw_list: Any,
    *,
    kind: str,
    min_defect_s: float,
    strict_gt: bool,
) -> list[dict[str, Any]]:
    if raw_list is None:
        return []
    if not isinstance(raw_list, list):
        raise UnitEconomicsValidationError(f"final_qa {kind} stretches must be a list")
    out: list[dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, Mapping):
            raise UnitEconomicsValidationError(f"final_qa {kind} stretch must be an object")
        start_s = _finite_nonneg_float(item.get("start_s"), field_name=f"{kind}.start_s")
        end_s = _finite_nonneg_float(item.get("end_s"), field_name=f"{kind}.end_s")
        if end_s < start_s:
            raise UnitEconomicsValidationError(f"final_qa {kind} stretch has end_s < start_s")
        span_s = round(end_s - start_s, 6)
        is_defect = (span_s > min_defect_s) if strict_gt else (span_s >= min_defect_s)
        if is_defect:
            out.append(
                {
                    "kind": kind,
                    "start_s": round(start_s, 6),
                    "end_s": round(end_s, 6),
                    "duration_s": span_s,
                    "reason": str(item.get("reason") or f"{kind} defect ({span_s:.3f}s)"),
                }
            )
    return out


def compute_usable_minutes(final_qa: Mapping[str, Any] | None) -> QAMeasurement:
    """Compute usable minutes = (measured_duration_s - merged_defect_duration_s) / 60 from a final QA record.

    When `final_qa` is None (no final QA gate record exists for the production), returns `qa_status="missing"` and
    `usable_minutes=None` so a production without final QA never gets a usable-minute value.
    """
    if final_qa is None:
        return QAMeasurement(
            qa_status="missing",
            measured_duration_s=None,
            defect_duration_s=None,
            usable_duration_s=None,
            usable_minutes=None,
            defect_spans=(),
            qa_record=None,
        )
    if not isinstance(final_qa, Mapping):
        raise UnitEconomicsValidationError("final_qa must be an object or null")

    media = final_qa.get("media") if isinstance(final_qa.get("media"), Mapping) else None
    raw_duration = final_qa.get("measured_duration_s")
    if raw_duration is None and media is not None:
        raw_duration = media.get("duration_s")
    if raw_duration is None:
        raise UnitEconomicsValidationError(
            "final_qa record must include measured_duration_s (or media.duration_s) from the delivered MP4"
        )
    measured_duration_s = round(_finite_pos_float(raw_duration, field_name="measured_duration_s"), 6)

    defect_entries: list[dict[str, Any]] = []
    intervals: list[tuple[float, float]] = []
    unspanned_defect_s = 0.0

    # 1. Explicit defect spans recorded by a QA gate.
    raw_defects = final_qa.get("defect_spans")
    if raw_defects is None:
        raw_defects = final_qa.get("defects")
    if raw_defects is not None:
        if not isinstance(raw_defects, list):
            raise UnitEconomicsValidationError("final_qa defect_spans must be a list")
        for idx, item in enumerate(raw_defects):
            if not isinstance(item, Mapping):
                raise UnitEconomicsValidationError(f"final_qa defect_spans[{idx}] must be an object")
            kind = str(item.get("kind") or "qa_defect").strip() or "qa_defect"
            reason = str(item.get("reason") or kind).strip()
            if "start_s" in item and "end_s" in item and item["start_s"] is not None and item["end_s"] is not None:
                start_s = _finite_nonneg_float(item["start_s"], field_name=f"defect_spans[{idx}].start_s")
                end_s = _finite_nonneg_float(item["end_s"], field_name=f"defect_spans[{idx}].end_s")
                if end_s < start_s:
                    raise UnitEconomicsValidationError(f"final_qa defect_spans[{idx}] has end_s < start_s")
                intervals.append((start_s, end_s))
                defect_entries.append(
                    {
                        "kind": kind,
                        "start_s": round(start_s, 6),
                        "end_s": round(end_s, 6),
                        "duration_s": round(end_s - start_s, 6),
                        "reason": reason,
                    }
                )
            elif "duration_s" in item and item["duration_s"] is not None:
                dur_s = _finite_nonneg_float(item["duration_s"], field_name=f"defect_spans[{idx}].duration_s")
                unspanned_defect_s += dur_s
                defect_entries.append(
                    {
                        "kind": kind,
                        "start_s": None,
                        "end_s": None,
                        "duration_s": round(dur_s, 6),
                        "reason": reason,
                    }
                )
            else:
                raise UnitEconomicsValidationError(f"final_qa defect_spans[{idx}] requires start_s/end_s or duration_s")

    # 2. Director `FinalQA.media` stretches exceeding canonical `director/measure.py` defect thresholds.
    if media is not None:
        for stretch in _parse_stretch_list(media.get("black"), kind="black", min_defect_s=MAX_BLACK_S, strict_gt=True):
            intervals.append((stretch["start_s"], stretch["end_s"]))
            defect_entries.append(stretch)
        for stretch in _parse_stretch_list(
            media.get("frozen"), kind="frozen", min_defect_s=MAX_FROZEN_S, strict_gt=True
        ):
            intervals.append((stretch["start_s"], stretch["end_s"]))
            defect_entries.append(stretch)
        for stretch in _parse_stretch_list(
            media.get("silent"), kind="silent", min_defect_s=NARRATION_SILENCE_S, strict_gt=False
        ):
            intervals.append((stretch["start_s"], stretch["end_s"]))
            defect_entries.append(stretch)

    merged = _merge_intervals(intervals, max_end=measured_duration_s)
    spanned_defect_s = sum(end - start for start, end in merged)

    # 3. Optional scalar `defect_duration_s` when no explicit spans or media stretches were given.
    if "defect_duration_s" in final_qa and final_qa["defect_duration_s"] is not None:
        explicit_defect_s = _finite_nonneg_float(final_qa["defect_duration_s"], field_name="defect_duration_s")
        if intervals or unspanned_defect_s > 0:
            computed_defect_s = min(measured_duration_s, spanned_defect_s + unspanned_defect_s)
            if abs(explicit_defect_s - computed_defect_s) > 1e-3:
                raise UnitEconomicsValidationError(
                    f"final_qa defect_duration_s ({explicit_defect_s}) disagrees with recorded defect spans "
                    f"({round(computed_defect_s, 6)})"
                )
        else:
            unspanned_defect_s = explicit_defect_s

    total_defect_s = round(min(measured_duration_s, spanned_defect_s + unspanned_defect_s), 6)
    usable_duration_s = round(max(0.0, measured_duration_s - total_defect_s), 6)
    usable_minutes = round(usable_duration_s / 60.0, 6)

    artifact_sha = final_qa.get("artifact_sha256")
    if artifact_sha is None and media is not None:
        artifact_sha = media.get("artifact_sha256")

    qa_record = {
        "source": str(final_qa.get("source") or ("director_final_qa" if media is not None else "final_qa_gate")),
        "passed": final_qa.get("passed"),
        "measured_duration_s": measured_duration_s,
        "defect_duration_s": total_defect_s,
        "usable_duration_s": usable_duration_s,
        "usable_minutes": usable_minutes,
        "merged_defect_intervals": [{"start_s": round(s, 6), "end_s": round(e, 6)} for s, e in merged],
        "defect_spans": defect_entries,
        "problems": list(media.get("problems", []))
        if media is not None and isinstance(media.get("problems"), list)
        else list(final_qa.get("problems", []) or []),
        "artifact_sha256": artifact_sha,
    }
    return QAMeasurement(
        qa_status="verified",
        measured_duration_s=measured_duration_s,
        defect_duration_s=total_defect_s,
        usable_duration_s=usable_duration_s,
        usable_minutes=usable_minutes,
        defect_spans=tuple(defect_entries),
        qa_record=qa_record,
    )


def normalize_revenue(raw: Mapping[str, Any] | None) -> RevenueRecord:
    """Validate revenue strictly from an authenticated analytics source; otherwise store as unavailable.

    No revenue may be estimated or inferred. Any attempt to pass unauthenticated revenue or RPM/CPM estimates raises
    `UnitEconomicsValidationError`.
    """
    if raw is None:
        return RevenueRecord(
            status="unavailable",
            authenticated=False,
            revenue_micros=None,
            revenue_usd=None,
            currency=None,
            source=None,
            retrieved_at=None,
            period_start=None,
            period_end=None,
        )
    if not isinstance(raw, Mapping):
        raise UnitEconomicsValidationError("revenue must be an object or null")

    forbidden_present = sorted(set(raw.keys()) & _FORBIDDEN_REVENUE_FIELDS)
    if forbidden_present:
        raise UnitEconomicsValidationError(
            f"revenue cannot be estimated or inferred; forbidden fields: {', '.join(forbidden_present)}"
        )

    raw_amount = raw.get("revenue_usd")
    raw_micros = raw.get("revenue_micros")
    has_amount = raw_amount is not None or raw_micros is not None
    authenticated = raw.get("authenticated")
    source_raw = raw.get("source")
    source = str(source_raw).strip() if source_raw is not None and str(source_raw).strip() else None

    if not has_amount:
        # Explicit unavailable revenue payload (e.g. analytics source did not return revenue).
        return RevenueRecord(
            status="unavailable",
            authenticated=False,
            revenue_micros=None,
            revenue_usd=None,
            currency=None,
            source=None,
            retrieved_at=None,
            period_start=None,
            period_end=None,
        )

    if authenticated is not True:
        raise UnitEconomicsValidationError(
            "revenue may only be stored when an authenticated analytics source returns it "
            "(authenticated=true required); no revenue may be estimated or inferred"
        )
    if not source:
        raise UnitEconomicsValidationError("authenticated revenue requires a non-empty analytics source name")
    lower_source = source.lower()
    if any(tok in lower_source for tok in _FORBIDDEN_REVENUE_SOURCE_TOKENS):
        raise UnitEconomicsValidationError(
            f"revenue source {source!r} indicates estimated or inferred revenue, which is prohibited"
        )
    if raw.get("retrieved_at") is None:
        raise UnitEconomicsValidationError("authenticated revenue requires a timezone-aware retrieved_at timestamp")
    retrieved_at = _parse_iso_datetime(raw["retrieved_at"], field_name="revenue.retrieved_at")
    period_start = _parse_iso_date(raw.get("period_start"), field_name="revenue.period_start")
    period_end = _parse_iso_date(raw.get("period_end"), field_name="revenue.period_end")
    if period_start is not None and period_end is not None and period_start > period_end:
        raise UnitEconomicsValidationError("revenue.period_start must be <= revenue.period_end")

    if raw_micros is not None:
        if isinstance(raw_micros, bool) or not isinstance(raw_micros, int) or raw_micros < 0:
            raise UnitEconomicsValidationError("revenue.revenue_micros must be a non-negative integer")
        revenue_micros = raw_micros
    else:
        revenue_micros = _to_micros(raw_amount, field_name="revenue.revenue_usd")

    currency = str(raw.get("currency") or "USD").strip().upper()[:8] or "USD"
    return RevenueRecord(
        status="available",
        authenticated=True,
        revenue_micros=revenue_micros,
        revenue_usd=_micros_to_usd(revenue_micros),
        currency=currency,
        source=source[:64],
        retrieved_at=retrieved_at,
        period_start=period_start,
        period_end=period_end,
    )


def _classify_ledger_entry_category(entry: AgentLedgerEntry) -> CostCategory:
    if entry.entry_kind == "agent":
        return "llm"
    provider = (entry.provider or "").strip().lower()
    operation = (entry.operation or "").strip().lower()
    if provider in _LLM_PROVIDER_NAMES and not operation.startswith(_NON_LLM_OP_PREFIXES):
        return "llm"
    return "provider"


def collect_db_cost_items(
    db: Session,
    tenant_id: uuid.UUID,
    job: Job,
    *,
    director_run: DirectorRun | None = None,
) -> list[CostLineItem]:
    """Collect job, provider, and LLM cost items from existing ledger and job tables without double-counting."""
    items: list[CostLineItem] = []
    seen_ledger_ids: set[uuid.UUID] = set()

    # 1. AgentLedgerEntry rows directly linked to job_id (shared by provider reservations and agent LLM calls).
    direct_entries = list(
        db.scalars(
            select(AgentLedgerEntry)
            .where(AgentLedgerEntry.tenant_id == tenant_id, AgentLedgerEntry.job_id == job.id)
            .order_by(AgentLedgerEntry.created_at.asc())
        ).all()
    )
    # Also include conversational agent runs that spawned this job via AgentAction.
    action_run_ids = list(
        db.scalars(
            select(AgentAction.run_id).where(
                AgentAction.tenant_id == tenant_id,
                AgentAction.job_id == job.id,
                AgentAction.run_id.is_not(None),
            )
        ).all()
    )
    if job.agent_run_id is not None and job.agent_run_id not in action_run_ids:
        action_run_ids.append(job.agent_run_id)
    run_entries: list[AgentLedgerEntry] = []
    if action_run_ids:
        run_entries = list(
            db.scalars(
                select(AgentLedgerEntry)
                .where(
                    AgentLedgerEntry.tenant_id == tenant_id,
                    AgentLedgerEntry.run_id.in_(action_run_ids),
                )
                .order_by(AgentLedgerEntry.created_at.asc())
            ).all()
        )

    has_ledger_provider = False
    has_ledger_llm = False
    for entry in [*direct_entries, *run_entries]:
        if entry.id in seen_ledger_ids:
            continue
        seen_ledger_ids.add(entry.id)
        category = _classify_ledger_entry_category(entry)
        if category == "provider":
            has_ledger_provider = True
        elif category == "llm":
            has_ledger_llm = True

        if entry.state == "settled":
            status: CostItemStatus = "reconciled"
            amount_micros = max(0, int(entry.actual_micros or 0))
        elif entry.state == "released":
            status = "reconciled"
            amount_micros = 0
        else:
            # reserved or uncertain: fail-closed reservation is still an estimate until reconciled.
            status = "estimated"
            amount_micros = max(0, int(entry.reserved_micros or 0))

        items.append(
            CostLineItem(
                category=category,
                source=f"agent_ledger:{entry.entry_kind}",
                status=status,
                amount_micros=amount_micros,
                provider=entry.provider,
                model=entry.model,
                reference_id=str(entry.id),
                note=entry.note or f"ledger state={entry.state}",
            )
        )

    # 2. Job.result recorded costs (job compute/render, director/research/metadata LLM, media provider).
    result = job.result if isinstance(job.result, dict) else {}
    for key in ("job_cost_usd", "compute_cost_usd", "render_cost_usd"):
        val = result.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
            rec_flag = bool(result.get(f"{key}_reconciled") or result.get("job_cost_reconciled"))
            items.append(
                CostLineItem(
                    category="job",
                    source=f"job_result.{key}",
                    status="reconciled" if rec_flag else "estimated",
                    amount_micros=_to_micros(val, field_name=f"job.result.{key}"),
                    reference_id=str(job.id),
                )
            )

    if not has_ledger_provider:
        media_usd = result.get("media_cost_usd")
        if isinstance(media_usd, (int, float)) and not isinstance(media_usd, bool) and media_usd >= 0:
            rec_flag = bool(result.get("media_cost_reconciled"))
            items.append(
                CostLineItem(
                    category="provider",
                    source="job_result.media_cost_usd",
                    status="reconciled" if rec_flag else "estimated",
                    amount_micros=_to_micros(media_usd, field_name="job.result.media_cost_usd"),
                    reference_id=str(job.id),
                )
            )

    if not has_ledger_llm:
        director_sec = result.get("director") if isinstance(result.get("director"), dict) else None
        research_sec = result.get("research") if isinstance(result.get("research"), dict) else None
        llm_sec = (
            director_sec if (director_sec and isinstance(director_sec.get("cost_usd"), (int, float))) else research_sec
        )
        llm_sec_name = "director" if llm_sec is director_sec else "research"
        if (
            isinstance(llm_sec, dict)
            and isinstance(llm_sec.get("cost_usd"), (int, float))
            and not isinstance(llm_sec.get("cost_usd"), bool)
        ):
            items.append(
                CostLineItem(
                    category="llm",
                    source=f"job_result.{llm_sec_name}.cost_usd",
                    status="reconciled" if llm_sec.get("reconciled") is True else "estimated",
                    amount_micros=_to_micros(llm_sec["cost_usd"], field_name=f"job.result.{llm_sec_name}.cost_usd"),
                    reference_id=str(job.id),
                )
            )
        meta_sec = result.get("metadata") if isinstance(result.get("metadata"), dict) else None
        if (
            isinstance(meta_sec, dict)
            and isinstance(meta_sec.get("cost_usd"), (int, float))
            and not isinstance(meta_sec.get("cost_usd"), bool)
        ):
            items.append(
                CostLineItem(
                    category="llm",
                    source="job_result.metadata.cost_usd",
                    status="reconciled" if meta_sec.get("reconciled") is True else "estimated",
                    amount_micros=_to_micros(meta_sec["cost_usd"], field_name="job.result.metadata.cost_usd"),
                    reference_id=str(job.id),
                )
            )

    # 3. Optional Agentic Director run costs if linked and not already covered.
    if director_run is not None:
        prod_log = director_run.production_log if isinstance(director_run.production_log, dict) else {}
        log_costs = prod_log.get("cost_items")
        if isinstance(log_costs, list) and log_costs:
            for raw_item in log_costs:
                if isinstance(raw_item, Mapping):
                    items.append(parse_cost_item(raw_item))
        elif not has_ledger_llm and isinstance(director_run.spent_usd, (int, float)) and director_run.spent_usd > 0:
            items.append(
                CostLineItem(
                    category="llm",
                    source="director_run.spent_usd",
                    status="reconciled" if prod_log.get("costs_reconciled") is True else "estimated",
                    amount_micros=_to_micros(director_run.spent_usd, field_name="director_run.spent_usd"),
                    model=director_run.model,
                    reference_id=str(director_run.id),
                )
            )

    return items


def extract_db_final_qa(
    job: Job,
    data_dir: Path | None,
    *,
    director_run: DirectorRun | None = None,
) -> dict[str, Any] | None:
    """Locate a final QA gate record on the job result, disk artifact, or linked DirectorRun, or return None."""
    result = job.result if isinstance(job.result, dict) else {}
    if isinstance(result.get("final_qa"), Mapping):
        return dict(result["final_qa"])
    if director_run is not None and isinstance(director_run.production_log, Mapping):
        dr_qa = director_run.production_log.get("final_qa")
        if isinstance(dr_qa, Mapping):
            return dict(dr_qa)
    if data_dir is not None:
        jdir = job_dir(data_dir, job.tenant_id, job.id)
        if jdir.is_dir():
            for candidate in sorted(jdir.glob("*final_qa*.json")):
                if candidate.is_file() and not candidate.is_symlink():
                    try:
                        parsed = json.loads(candidate.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        continue
                    if isinstance(parsed, dict):
                        return parsed
    return None


def _infer_video_format(
    *,
    explicit_format: str | None,
    yt_record: YouTubeVideoAnalytics | None,
    retention_snap: RetentionTimelineSnapshotRow | None,
    job: Job,
    director_run: DirectorRun | None,
) -> tuple[str, dict[str, Any]]:
    meta: dict[str, Any] = {
        "template": job.template,
        "job_kind": job.kind,
    }
    options = job.options if isinstance(job.options, dict) else {}
    if options.get("aspect_ratio"):
        meta["aspect_ratio"] = str(options["aspect_ratio"])
    if director_run is not None:
        meta["director_format"] = director_run.format
    if yt_record is not None:
        meta["youtube_video_format"] = yt_record.video_format
    if retention_snap is not None:
        meta["retention_format_key"] = retention_snap.format_key

    if explicit_format is not None and explicit_format.strip():
        return explicit_format.strip()[:32], meta
    if yt_record is not None:
        return yt_record.video_format, meta
    if retention_snap is not None:
        return retention_snap.format_key[:32], meta
    if director_run is not None:
        return ("long_form" if director_run.format == "16:9" else "short"), meta
    aspect = str(options.get("aspect_ratio") or "").strip()
    if aspect == "16:9" or "landscape" in (job.template or "").lower():
        return "long_form", meta
    if aspect == "9:16" or job.kind == "video":
        return "short", meta
    return "unknown", meta


def _join_platform_metrics_db(
    db: Session,
    tenant_id: uuid.UUID,
    *,
    production_id: uuid.UUID,
    publication: Publication | None,
    youtube_analytics_record_id: uuid.UUID | None,
    retention_snapshot_id: uuid.UUID | None,
    platform_metrics_override: Mapping[str, Any] | None,
) -> tuple[
    YouTubeVideoAnalytics | None,
    RetentionTimelineSnapshotRow | None,
    dict[str, Any] | None,
]:
    yt_record: YouTubeVideoAnalytics | None = None
    if youtube_analytics_record_id is not None:
        yt_record = db.scalar(
            select(YouTubeVideoAnalytics).where(
                YouTubeVideoAnalytics.id == youtube_analytics_record_id,
                YouTubeVideoAnalytics.tenant_id == tenant_id,
            )
        )
        if yt_record is None:
            raise UnitEconomicsNotFoundError("YouTube analytics record not found")
        if yt_record.job_id is not None and yt_record.job_id != production_id:
            raise UnitEconomicsValidationError("youtube_analytics_record_id belongs to a different production_id")
        if (
            publication is not None
            and yt_record.publication_id is not None
            and yt_record.publication_id != publication.id
        ):
            raise UnitEconomicsValidationError(
                "youtube_analytics_record_id belongs to a different publication_receipt_id"
            )
    else:
        q = select(YouTubeVideoAnalytics).where(YouTubeVideoAnalytics.tenant_id == tenant_id)
        if publication is not None:
            yt_record = db.scalar(
                q.where(YouTubeVideoAnalytics.publication_id == publication.id)
                .order_by(YouTubeVideoAnalytics.retrieved_at.desc())
                .limit(1)
            )
        if yt_record is None:
            yt_record = db.scalar(
                q.where(YouTubeVideoAnalytics.job_id == production_id)
                .order_by(YouTubeVideoAnalytics.retrieved_at.desc())
                .limit(1)
            )

    ret_snap: RetentionTimelineSnapshotRow | None = None
    if retention_snapshot_id is not None:
        ret_snap = db.scalar(
            select(RetentionTimelineSnapshotRow).where(
                RetentionTimelineSnapshotRow.id == retention_snapshot_id,
                RetentionTimelineSnapshotRow.tenant_id == tenant_id,
            )
        )
        if ret_snap is None:
            raise UnitEconomicsNotFoundError("retention timeline snapshot not found")
        if ret_snap.job_id is not None and ret_snap.job_id != production_id:
            raise UnitEconomicsValidationError("retention_snapshot_id belongs to a different production_id")
    else:
        rq = select(RetentionTimelineSnapshotRow).where(RetentionTimelineSnapshotRow.tenant_id == tenant_id)
        if publication is not None:
            ret_snap = db.scalar(
                rq.where(RetentionTimelineSnapshotRow.publication_id == publication.id)
                .order_by(RetentionTimelineSnapshotRow.retrieved_at.desc())
                .limit(1)
            )
        if ret_snap is None:
            ret_snap = db.scalar(
                rq.where(RetentionTimelineSnapshotRow.job_id == production_id)
                .order_by(RetentionTimelineSnapshotRow.retrieved_at.desc())
                .limit(1)
            )

    post_snap: PostMetricSnapshot | None = None
    if publication is not None:
        post_snap = db.scalar(
            select(PostMetricSnapshot)
            .where(
                PostMetricSnapshot.tenant_id == tenant_id,
                PostMetricSnapshot.publication_id == publication.id,
            )
            .order_by(PostMetricSnapshot.metric_date.desc(), PostMetricSnapshot.synced_at.desc())
            .limit(1)
        )

    metrics: dict[str, Any] = {}
    if yt_record is not None:
        metrics["youtube_analytics"] = {
            "record_id": str(yt_record.id),
            "external_video_id": yt_record.external_video_id,
            "video_format": yt_record.video_format,
            "period_start": yt_record.period_start.isoformat(),
            "period_end": yt_record.period_end.isoformat(),
            "retrieved_at": yt_record.retrieved_at.isoformat(),
            "views": yt_record.views,
            "watch_time_minutes": yt_record.watch_time_minutes,
            "avg_view_duration_seconds": yt_record.avg_view_duration_seconds,
            "avg_view_percentage": yt_record.avg_view_percentage,
            "subscribers_gained": yt_record.subscribers_gained,
            "subscribers_lost": yt_record.subscribers_lost,
            "likes": yt_record.likes,
            "comments": yt_record.comments,
            "shares": yt_record.shares,
            "impressions": yt_record.impressions,
            "impressions_ctr": yt_record.impressions_ctr,
        }
    if post_snap is not None:
        metrics["post_metrics"] = {
            "snapshot_id": str(post_snap.id),
            "platform": post_snap.platform,
            "external_post_id": post_snap.external_post_id,
            "metric_date": post_snap.metric_date.isoformat(),
            "synced_at": post_snap.synced_at.isoformat(),
            "views": post_snap.views,
            "watch_seconds": post_snap.watch_seconds,
            "likes": post_snap.likes,
            "comments": post_snap.comments,
            "shares": post_snap.shares,
            "impressions": post_snap.impressions,
            "source": post_snap.source,
        }
    if ret_snap is not None:
        metrics["retention_timeline"] = {
            "snapshot_id": str(ret_snap.id),
            "format_key": ret_snap.format_key,
            "retention_status": ret_snap.retention_status,
            "hook_retention_ratio": ret_snap.hook_retention_ratio,
            "opening_segment_retention_ratio": ret_snap.opening_segment_retention_ratio,
            "point_count": ret_snap.point_count,
            "retrieved_at": ret_snap.retrieved_at.isoformat(),
        }
    if platform_metrics_override is not None:
        if not isinstance(platform_metrics_override, Mapping):
            raise UnitEconomicsValidationError("platform_metrics must be an object")
        for key, val in platform_metrics_override.items():
            metrics[str(key)] = val

    return yt_record, ret_snap, (metrics or None)


def row_to_dict(row: ProductionUnitEconomicsRow) -> dict[str, Any]:
    """Serialize one persisted `ProductionUnitEconomicsRow` into the canonical API payload."""
    total_usd = _micros_to_usd(row.total_cost_micros)
    return {
        "record_id": str(row.id),
        "tenant_id": str(row.tenant_id),
        "production_id": str(row.production_id),
        "job_id": str(row.production_id),
        "publication_receipt_id": str(row.publication_receipt_id) if row.publication_receipt_id else None,
        "director_run_id": str(row.director_run_id) if row.director_run_id else None,
        "channel_profile_id": str(row.channel_profile_id) if row.channel_profile_id else None,
        "youtube_analytics_record_id": (
            str(row.youtube_analytics_record_id) if row.youtube_analytics_record_id else None
        ),
        "retention_snapshot_id": str(row.retention_snapshot_id) if row.retention_snapshot_id else None,
        "publication_receipt": {
            "publication_receipt_id": str(row.publication_receipt_id) if row.publication_receipt_id else None,
            "platform": row.platform,
            "external_video_id": row.external_video_id,
            "artifact_sha256": row.artifact_sha256,
            "metadata_version": row.metadata_version,
        },
        "format": {
            "video_format": row.video_format,
            "metadata": dict(row.format_metadata or {}),
        },
        "video_format": row.video_format,
        "costs": {
            "total_usd": total_usd,
            "reconciled_usd": _micros_to_usd(row.reconciled_cost_micros),
            "estimated_usd": _micros_to_usd(row.estimated_cost_micros),
            "total_micros": row.total_cost_micros,
            "reconciled_micros": row.reconciled_cost_micros,
            "estimated_micros": row.estimated_cost_micros,
            "status": row.cost_status,
            "by_category": {
                "job": {
                    "total_usd": _micros_to_usd(row.job_cost_micros),
                    "reconciled_usd": _micros_to_usd(row.job_reconciled_micros),
                    "estimated_usd": _micros_to_usd(row.job_estimated_micros),
                    "total_micros": row.job_cost_micros,
                    "reconciled_micros": row.job_reconciled_micros,
                    "estimated_micros": row.job_estimated_micros,
                    "status": row.job_cost_status,
                },
                "provider": {
                    "total_usd": _micros_to_usd(row.provider_cost_micros),
                    "reconciled_usd": _micros_to_usd(row.provider_reconciled_micros),
                    "estimated_usd": _micros_to_usd(row.provider_estimated_micros),
                    "total_micros": row.provider_cost_micros,
                    "reconciled_micros": row.provider_reconciled_micros,
                    "estimated_micros": row.provider_estimated_micros,
                    "status": row.provider_cost_status,
                },
                "llm": {
                    "total_usd": _micros_to_usd(row.llm_cost_micros),
                    "reconciled_usd": _micros_to_usd(row.llm_reconciled_micros),
                    "estimated_usd": _micros_to_usd(row.llm_estimated_micros),
                    "total_micros": row.llm_cost_micros,
                    "reconciled_micros": row.llm_reconciled_micros,
                    "estimated_micros": row.llm_estimated_micros,
                    "status": row.llm_cost_status,
                },
            },
            "items": list(row.cost_items or []),
        },
        "unit_economics": {
            "cost_per_completed_video_usd": row.cost_per_completed_video_usd,
            "cost_per_usable_minute_usd": row.cost_per_usable_minute_usd,
            "denominators": {
                "completed_videos": row.completed_videos_denominator,
                "measured_duration_s": row.measured_duration_s,
                "defect_duration_s": row.defect_duration_s,
                "usable_duration_s": row.usable_duration_s,
                "usable_minutes": row.usable_minutes_denominator,
            },
        },
        "qa": {
            "status": row.qa_status,
            "measured_duration_s": row.measured_duration_s,
            "defect_duration_s": row.defect_duration_s,
            "usable_duration_s": row.usable_duration_s,
            "usable_minutes": row.usable_minutes_denominator,
            "record": row.qa_record,
        },
        "revenue": {
            "status": row.revenue_status,
            "authenticated": row.revenue_authenticated,
            "revenue_usd": row.revenue_usd,
            "revenue_micros": row.revenue_micros,
            "currency": row.revenue_currency,
            "source": row.revenue_source,
            "retrieved_at": row.revenue_retrieved_at.isoformat() if row.revenue_retrieved_at else None,
            "period_start": row.revenue_period_start.isoformat() if row.revenue_period_start else None,
            "period_end": row.revenue_period_end.isoformat() if row.revenue_period_end else None,
            "net_margin_usd": row.net_margin_usd,
            "roi_ratio": row.roi_ratio,
        },
        "platform_metrics": row.platform_metrics,
        "feedback_loop_complete": row.feedback_loop_complete,
        "schema_version": row.schema_version,
        "metric_definitions": dict(row.metric_definitions or metric_definitions_snapshot()),
        "computed_at": row.computed_at.isoformat(),
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def record_production_unit_economics_db(
    db: Session,
    settings: Settings,
    *,
    tenant_id: uuid.UUID,
    production_id: uuid.UUID,
    publication_receipt_id: uuid.UUID | None = None,
    director_run_id: uuid.UUID | None = None,
    youtube_analytics_record_id: uuid.UUID | None = None,
    retention_snapshot_id: uuid.UUID | None = None,
    video_format: str | None = None,
    completed_videos: int | None = None,
    cost_items: Sequence[Mapping[str, Any]] | None = None,
    auto_collect_costs: bool = True,
    final_qa: Mapping[str, Any] | None = None,
    final_qa_provided: bool = False,
    revenue: Mapping[str, Any] | None = None,
    platform_metrics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute and idempotently upsert a `ProductionUnitEconomicsRow` for one tenant-owned production."""
    job = db.scalar(select(Job).where(Job.id == production_id, Job.tenant_id == tenant_id))
    if job is None:
        raise UnitEconomicsNotFoundError("production job not found")

    publication: Publication | None = None
    if publication_receipt_id is not None:
        publication = db.scalar(
            select(Publication).where(
                Publication.id == publication_receipt_id,
                Publication.tenant_id == tenant_id,
            )
        )
        if publication is None:
            raise UnitEconomicsNotFoundError("publication receipt not found")
        if publication.job_id is not None and publication.job_id != production_id:
            raise UnitEconomicsValidationError("publication_receipt_id is linked to a different production_id")
    else:
        publication = db.scalar(
            select(Publication)
            .where(
                Publication.tenant_id == tenant_id,
                Publication.job_id == production_id,
                Publication.state != PublicationState.CANCELED,
            )
            .order_by(Publication.updated_at.desc())
            .limit(1)
        )

    director_run: DirectorRun | None = None
    if director_run_id is not None:
        director_run = db.scalar(
            select(DirectorRun).where(
                DirectorRun.id == director_run_id,
                DirectorRun.tenant_id == tenant_id,
            )
        )
        if director_run is None:
            raise UnitEconomicsNotFoundError("director run not found")

    # 1. Costs: recorded job + provider + LLM costs, each flagged estimated or reconciled.
    all_items: list[CostLineItem | Mapping[str, Any]] = []
    if auto_collect_costs:
        all_items.extend(collect_db_cost_items(db, tenant_id, job, director_run=director_run))
    if cost_items:
        all_items.extend(cost_items)
    costs = aggregate_costs(all_items)

    # 2. Completed videos denominator.
    if completed_videos is not None:
        if isinstance(completed_videos, bool) or not isinstance(completed_videos, int) or completed_videos < 0:
            raise UnitEconomicsValidationError("completed_videos must be a non-negative integer")
        completed_denom = completed_videos
    else:
        is_completed = job.status == JobStatus.SUCCEEDED or (
            publication is not None and publication.state == PublicationState.PUBLISHED
        )
        completed_denom = 1 if is_completed else 0
    cost_per_video = round(costs.total_usd / completed_denom, 6) if completed_denom > 0 else None

    # 3. Usable minutes from final QA gate (missing final QA -> no usable-minute value).
    qa_source = (
        final_qa if final_qa_provided else extract_db_final_qa(job, settings.data_dir, director_run=director_run)
    )
    qa = compute_usable_minutes(qa_source)
    cost_per_usable_min = (
        round(costs.total_usd / qa.usable_minutes, 6)
        if qa.usable_minutes is not None and qa.usable_minutes > 0
        else None
    )

    # 4. Authorized revenue (authenticated analytics source only; never estimated or inferred).
    rev = normalize_revenue(revenue)
    net_margin: float | None = None
    roi_ratio: float | None = None
    if rev.status == "available" and rev.revenue_usd is not None:
        net_margin = round(rev.revenue_usd - costs.total_usd, 6)
        roi_ratio = round(net_margin / costs.total_usd, 6) if costs.total_usd > 0 else None

    # 5. Join platform metrics on (production_id, publication_receipt_id).
    yt_record, ret_snap, joined_metrics = _join_platform_metrics_db(
        db,
        tenant_id,
        production_id=production_id,
        publication=publication,
        youtube_analytics_record_id=youtube_analytics_record_id,
        retention_snapshot_id=retention_snapshot_id,
        platform_metrics_override=platform_metrics,
    )

    resolved_format, format_meta = _infer_video_format(
        explicit_format=video_format,
        yt_record=yt_record,
        retention_snap=ret_snap,
        job=job,
        director_run=director_run,
    )
    channel_profile_id = (
        publication.channel_profile_id
        if publication is not None
        else (job.channel_profile_id or (yt_record.channel_profile_id if yt_record is not None else None))
    )
    artifact_sha = (
        publication.artifact_sha256
        if publication is not None
        else (qa.qa_record.get("artifact_sha256") if isinstance(qa.qa_record, dict) else None)
    )
    if isinstance(artifact_sha, dict):
        artifact_sha = artifact_sha.get("output.mp4")
    if artifact_sha is not None:
        artifact_sha = str(artifact_sha)[:64]

    external_video_id = (
        publication.external_video_id
        if publication is not None and publication.external_video_id
        else (yt_record.external_video_id if yt_record is not None else None)
    )
    platform = publication.platform if publication is not None else ("youtube" if yt_record is not None else None)
    metadata_version = publication.metadata_version if publication is not None else None

    feedback_loop_complete = bool(
        publication is not None and joined_metrics is not None and resolved_format != "unknown"
    )

    pub_id = publication.id if publication is not None else None
    existing_q = select(ProductionUnitEconomicsRow).where(
        ProductionUnitEconomicsRow.tenant_id == tenant_id,
        ProductionUnitEconomicsRow.production_id == production_id,
    )
    if pub_id is not None:
        existing_q = existing_q.where(ProductionUnitEconomicsRow.publication_receipt_id == pub_id)
    else:
        existing_q = existing_q.where(ProductionUnitEconomicsRow.publication_receipt_id.is_(None))
    row = db.scalar(existing_q)

    now = utcnow()
    if row is None:
        row = ProductionUnitEconomicsRow(
            tenant_id=tenant_id,
            production_id=production_id,
            publication_receipt_id=pub_id,
            created_at=now,
        )
        db.add(row)

    row.director_run_id = director_run.id if director_run is not None else None
    row.channel_profile_id = channel_profile_id
    row.youtube_analytics_record_id = yt_record.id if yt_record is not None else None
    row.retention_snapshot_id = ret_snap.id if ret_snap is not None else None
    row.external_video_id = external_video_id
    row.platform = platform
    row.artifact_sha256 = artifact_sha
    row.metadata_version = metadata_version
    row.video_format = resolved_format
    row.format_metadata = format_meta
    row.job_cost_micros = costs.job.total_micros
    row.job_reconciled_micros = costs.job.reconciled_micros
    row.job_estimated_micros = costs.job.estimated_micros
    row.job_cost_status = costs.job.status
    row.provider_cost_micros = costs.provider.total_micros
    row.provider_reconciled_micros = costs.provider.reconciled_micros
    row.provider_estimated_micros = costs.provider.estimated_micros
    row.provider_cost_status = costs.provider.status
    row.llm_cost_micros = costs.llm.total_micros
    row.llm_reconciled_micros = costs.llm.reconciled_micros
    row.llm_estimated_micros = costs.llm.estimated_micros
    row.llm_cost_status = costs.llm.status
    row.total_cost_micros = costs.total_micros
    row.reconciled_cost_micros = costs.reconciled_micros
    row.estimated_cost_micros = costs.estimated_micros
    row.cost_status = costs.status
    row.cost_items = [item.to_dict() for item in costs.items]
    row.completed_videos_denominator = completed_denom
    row.cost_per_completed_video_usd = cost_per_video
    row.qa_status = qa.qa_status
    row.measured_duration_s = qa.measured_duration_s
    row.defect_duration_s = qa.defect_duration_s
    row.usable_duration_s = qa.usable_duration_s
    row.usable_minutes_denominator = qa.usable_minutes
    row.cost_per_usable_minute_usd = cost_per_usable_min
    row.qa_record = qa.qa_record
    row.revenue_status = rev.status
    row.revenue_authenticated = rev.authenticated
    row.revenue_micros = rev.revenue_micros
    row.revenue_usd = rev.revenue_usd
    row.revenue_currency = rev.currency
    row.revenue_source = rev.source
    row.revenue_retrieved_at = rev.retrieved_at
    row.revenue_period_start = rev.period_start
    row.revenue_period_end = rev.period_end
    row.net_margin_usd = net_margin
    row.roi_ratio = roi_ratio
    row.platform_metrics = joined_metrics
    row.feedback_loop_complete = feedback_loop_complete
    row.schema_version = SCHEMA_VERSION
    row.metric_definitions = metric_definitions_snapshot()
    row.computed_at = now
    row.updated_at = now
    db.flush()
    return row_to_dict(row)


def _summarize_rows(rows: Sequence[ProductionUnitEconomicsRow]) -> dict[str, Any]:
    total_micros = sum(r.total_cost_micros for r in rows)
    reconciled_micros = sum(r.reconciled_cost_micros for r in rows)
    estimated_micros = sum(r.estimated_cost_micros for r in rows)
    job_micros = sum(r.job_cost_micros for r in rows)
    provider_micros = sum(r.provider_cost_micros for r in rows)
    llm_micros = sum(r.llm_cost_micros for r in rows)

    completed_videos = sum(r.completed_videos_denominator for r in rows)
    qa_verified_rows = [r for r in rows if r.qa_status == "verified" and r.usable_minutes_denominator is not None]
    qa_verified_cost_micros = sum(r.total_cost_micros for r in qa_verified_rows)
    total_usable_minutes = round(sum(float(r.usable_minutes_denominator or 0.0) for r in qa_verified_rows), 6)

    available_rev_rows = [r for r in rows if r.revenue_status == "available" and r.revenue_micros is not None]
    unavailable_rev_count = len(rows) - len(available_rev_rows)
    available_rev_micros = sum(int(r.revenue_micros or 0) for r in available_rev_rows)

    total_usd = _micros_to_usd(total_micros)
    qa_verified_cost_usd = _micros_to_usd(qa_verified_cost_micros)
    return {
        "production_count": len(rows),
        "feedback_loop_complete_count": sum(1 for r in rows if r.feedback_loop_complete),
        "costs": {
            "total_usd": total_usd,
            "reconciled_usd": _micros_to_usd(reconciled_micros),
            "estimated_usd": _micros_to_usd(estimated_micros),
            "job_usd": _micros_to_usd(job_micros),
            "provider_usd": _micros_to_usd(provider_micros),
            "llm_usd": _micros_to_usd(llm_micros),
            "total_micros": total_micros,
            "reconciled_micros": reconciled_micros,
            "estimated_micros": estimated_micros,
        },
        "denominators": {
            "completed_videos": completed_videos,
            "qa_verified_productions": len(qa_verified_rows),
            "qa_missing_productions": len(rows) - len(qa_verified_rows),
            "usable_minutes": total_usable_minutes if qa_verified_rows else None,
        },
        "cost_per_completed_video_usd": (round(total_usd / completed_videos, 6) if completed_videos > 0 else None),
        "cost_per_usable_minute_usd": (
            round(qa_verified_cost_usd / total_usable_minutes, 6)
            if qa_verified_rows and total_usable_minutes > 0
            else None
        ),
        "revenue": {
            "available_count": len(available_rev_rows),
            "unavailable_count": unavailable_rev_count,
            "total_authenticated_revenue_usd": (_micros_to_usd(available_rev_micros) if available_rev_rows else None),
            "status": "available" if available_rev_rows else "unavailable",
        },
    }


def summarize_unit_economics(
    rows: Sequence[ProductionUnitEconomicsRow],
    *,
    tenant_id: uuid.UUID,
) -> dict[str, Any]:
    """Summarize stored unit economics overall and strictly separated by `video_format`."""
    formats = sorted({r.video_format for r in rows})
    by_format = {fmt: _summarize_rows([r for r in rows if r.video_format == fmt]) for fmt in formats}
    return {
        "tenant_id": str(tenant_id),
        "overall": _summarize_rows(rows),
        "by_format": by_format,
        "schema_version": SCHEMA_VERSION,
        "metric_definitions": metric_definitions_snapshot(),
    }


def list_unit_economics_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    production_id: uuid.UUID | None = None,
    publication_receipt_id: uuid.UUID | None = None,
    channel_profile_id: uuid.UUID | None = None,
    video_format: str | None = None,
    cost_status: str | None = None,
    qa_status: str | None = None,
    revenue_status: str | None = None,
    feedback_loop_complete: bool | None = None,
    limit: int = 100,
) -> list[ProductionUnitEconomicsRow]:
    if cost_status is not None and cost_status not in AGGREGATE_COST_STATUSES:
        raise UnitEconomicsValidationError(f"invalid cost_status {cost_status!r}")
    if qa_status is not None and qa_status not in QA_STATUSES:
        raise UnitEconomicsValidationError(f"invalid qa_status {qa_status!r}")
    if revenue_status is not None and revenue_status not in REVENUE_STATUSES:
        raise UnitEconomicsValidationError(f"invalid revenue_status {revenue_status!r}")
    if channel_profile_id is not None:
        channel = db.scalar(
            select(ChannelProfile.id).where(
                ChannelProfile.id == channel_profile_id,
                ChannelProfile.tenant_id == tenant_id,
            )
        )
        if channel is None:
            raise UnitEconomicsNotFoundError("channel profile not found")

    q = select(ProductionUnitEconomicsRow).where(ProductionUnitEconomicsRow.tenant_id == tenant_id)
    if production_id is not None:
        q = q.where(ProductionUnitEconomicsRow.production_id == production_id)
    if publication_receipt_id is not None:
        q = q.where(ProductionUnitEconomicsRow.publication_receipt_id == publication_receipt_id)
    if channel_profile_id is not None:
        q = q.where(ProductionUnitEconomicsRow.channel_profile_id == channel_profile_id)
    if video_format is not None:
        q = q.where(ProductionUnitEconomicsRow.video_format == video_format)
    if cost_status is not None:
        q = q.where(ProductionUnitEconomicsRow.cost_status == cost_status)
    if qa_status is not None:
        q = q.where(ProductionUnitEconomicsRow.qa_status == qa_status)
    if revenue_status is not None:
        q = q.where(ProductionUnitEconomicsRow.revenue_status == revenue_status)
    if feedback_loop_complete is not None:
        q = q.where(ProductionUnitEconomicsRow.feedback_loop_complete.is_(feedback_loop_complete))
    q = q.order_by(ProductionUnitEconomicsRow.updated_at.desc()).limit(limit)
    return list(db.scalars(q).all())


def get_unit_economics_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    record_id: uuid.UUID,
) -> dict[str, Any]:
    row = db.scalar(
        select(ProductionUnitEconomicsRow).where(
            ProductionUnitEconomicsRow.id == record_id,
            ProductionUnitEconomicsRow.tenant_id == tenant_id,
        )
    )
    if row is None:
        raise UnitEconomicsNotFoundError("unit economics record not found")
    return row_to_dict(row)


def get_production_unit_economics_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    production_id: uuid.UUID,
) -> dict[str, Any]:
    job = db.scalar(select(Job.id).where(Job.id == production_id, Job.tenant_id == tenant_id))
    if job is None:
        raise UnitEconomicsNotFoundError("production job not found")
    rows = list(
        db.scalars(
            select(ProductionUnitEconomicsRow)
            .where(
                ProductionUnitEconomicsRow.tenant_id == tenant_id,
                ProductionUnitEconomicsRow.production_id == production_id,
            )
            .order_by(ProductionUnitEconomicsRow.updated_at.desc())
        ).all()
    )
    return {
        "production_id": str(production_id),
        "job_id": str(production_id),
        "count": len(rows),
        "records": [row_to_dict(r) for r in rows],
        "summary": summarize_unit_economics(rows, tenant_id=tenant_id),
        "schema_version": SCHEMA_VERSION,
        "metric_definitions": metric_definitions_snapshot(),
    }


def get_publication_unit_economics_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    publication_id: uuid.UUID,
) -> dict[str, Any]:
    pub = db.scalar(
        select(Publication).where(
            Publication.id == publication_id,
            Publication.tenant_id == tenant_id,
        )
    )
    if pub is None:
        raise UnitEconomicsNotFoundError("publication receipt not found")
    row = db.scalar(
        select(ProductionUnitEconomicsRow)
        .where(
            ProductionUnitEconomicsRow.tenant_id == tenant_id,
            ProductionUnitEconomicsRow.publication_receipt_id == publication_id,
        )
        .order_by(ProductionUnitEconomicsRow.updated_at.desc())
        .limit(1)
    )
    if row is None:
        raise UnitEconomicsNotFoundError("no unit economics record for this publication receipt")
    return row_to_dict(row)


def delete_unit_economics_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    record_id: uuid.UUID,
) -> None:
    row = db.scalar(
        select(ProductionUnitEconomicsRow).where(
            ProductionUnitEconomicsRow.id == record_id,
            ProductionUnitEconomicsRow.tenant_id == tenant_id,
        )
    )
    if row is None:
        raise UnitEconomicsNotFoundError("unit economics record not found")
    db.delete(row)
    db.flush()


def build_offline_feedback_loop_fixture(
    *,
    production_id: uuid.UUID,
    publication_receipt_id: uuid.UUID,
    external_video_id: str = "yt_fixture_feedback_001",
    artifact_sha256: str = "a" * 64,
    include_authenticated_revenue: bool = True,
) -> dict[str, Any]:
    """Deterministic offline fixture receipt demonstrating the section 7 feedback-loop gate.

    Links production cost (job + provider + LLM, with both reconciled and estimated items), final QA usable minutes
    (measured MP4 duration minus QA defect stretches), format (`long_form`), authorized publication receipt, and
    VS-12-007 YouTube Analytics platform metrics on `(production_id, publication_receipt_id)`.
    """
    retrieved_at = "2026-12-14T18:00:00+00:00"
    payload: dict[str, Any] = {
        "production_id": str(production_id),
        "publication_receipt_id": str(publication_receipt_id),
        "video_format": "long_form",
        "completed_videos": 1,
        "cost_items": [
            {
                "category": "job",
                "source": "render_compute_fixture",
                "status": "estimated",
                "amount_usd": 0.02,
                "note": "CPU render estimate (1920x1080 30fps)",
            },
            {
                "category": "provider",
                "source": "agent_ledger:provider",
                "status": "reconciled",
                "amount_usd": 0.18,
                "provider": "fish_audio",
                "model": "drama-3",
                "reference_id": f"prov-{production_id.hex[:8]}",
            },
            {
                "category": "llm",
                "source": "agent_ledger:agent",
                "status": "reconciled",
                "amount_usd": 0.25,
                "provider": "openrouter",
                "model": "anthropic/claude-haiku-5.5",
                "reference_id": f"llm-{production_id.hex[:8]}",
            },
        ],
        "final_qa": {
            "source": "director_final_qa",
            "passed": True,
            "media": {
                "duration_s": 186.0,
                "loudness_lufs": -14.2,
                "black": [{"start_s": 12.0, "end_s": 14.0}],
                "frozen": [{"start_s": 90.0, "end_s": 94.0}],
                "silent": [],
                "problems": [
                    "black picture 2.0s at 12.0s",
                    "frozen picture 4.0s at 90.0s",
                ],
                "artifact_sha256": {"output.mp4": artifact_sha256},
            },
        },
        "platform_metrics": {
            "authorized_source": "youtube_analytics_v2_offline_fixture",
            "external_video_id": external_video_id,
            "period_start": "2026-12-01",
            "period_end": "2026-12-14",
            "retrieved_at": retrieved_at,
            "views": 14250,
            "watch_time_minutes": 28500.0,
            "avg_view_duration_seconds": 120.0,
            "subscribers_gained": 210,
            "impressions": 190000,
            "impressions_ctr": 7.5,
        },
    }
    if include_authenticated_revenue:
        payload["revenue"] = {
            "authenticated": True,
            "source": "youtube_analytics_api",
            "revenue_usd": 18.45,
            "currency": "USD",
            "retrieved_at": retrieved_at,
            "period_start": "2026-12-01",
            "period_end": "2026-12-14",
        }
    return payload
