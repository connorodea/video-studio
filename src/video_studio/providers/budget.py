"""Per-job USD budget, canonical model pricing, persisted generation reservations, and provider fallback.

This module is the single source of truth for paid AI media spend caps and pricing across Replicate, fal.ai,
and generative media tools (`video_studio.tools.generative`).
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from video_studio.providers.base import MediaProvider, MediaResult, ProviderError

RequestStatus = Literal["reserved", "settled", "released", "uncertain"]

# Canonical per-model pricing table (USD per unit). Single source of truth for paid media tools & providers.
MODEL_PRICING: dict[str, dict[str, Any]] = {
    "fal:fal-ai/flux-pro/v1/fill": {"unit": "megapixel", "unit_price_usd": 0.05},
    "replicate:black-forest-labs/flux-fill-pro": {"unit": "megapixel", "unit_price_usd": 0.05},
    "replicate:allenhooo/lama": {"unit": "run", "unit_price_usd": 0.002},
    "fal:fal-ai/wan-vace-14b/inpainting": {"unit": "second", "unit_price_usd": 0.08},
    "replicate:wan-video/wan-2.1-vace": {"unit": "second", "unit_price_usd": 0.08},
    "fal:fal-ai/veed/fabric-1.0": {
        "unit": "second",
        "unit_price_usd": 0.08,
        "by_resolution": {"480p": 0.08, "720p": 0.15},
    },
    "replicate:wan-video/wan-2.2-s2v": {"unit": "second", "unit_price_usd": 0.10},
}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_raw = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_raw)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


@dataclass(frozen=True)
class CostEstimate:
    """Pre-run cost estimate for a paid provider call; `estimated_usd` is None with `reason` when unknown."""

    estimated_usd: float | None
    provider: str
    model: str
    unit: str | None = None
    quantity: float | None = None
    unit_price_usd: float | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "estimated_usd": self.estimated_usd,
            "provider": self.provider,
            "model": self.model,
            "unit": self.unit,
            "quantity": self.quantity,
            "unit_price_usd": self.unit_price_usd,
            "reason": self.reason,
        }


def estimate_model_cost(
    provider: str,
    model: str,
    *,
    quantity: float | None,
    expected_unit: str,
    resolution: str | None = None,
    pricing_overrides: Mapping[str, dict[str, Any] | None] | None = None,
) -> CostEstimate:
    """Compute a pre-run cost estimate from canonical `MODEL_PRICING` (or optional explicit overrides)."""
    key = f"{provider}:{model}"
    table: dict[str, dict[str, Any] | None] = dict(MODEL_PRICING)
    if pricing_overrides:
        table.update(pricing_overrides)
    if key not in table or table[key] is None:
        return CostEstimate(
            estimated_usd=None,
            provider=provider,
            model=model,
            unit=expected_unit,
            quantity=quantity,
            unit_price_usd=None,
            reason=f"no pricing configured in providers.budget.MODEL_PRICING for {key!r}",
        )
    entry = table[key]
    assert entry is not None
    unit = str(entry.get("unit") or expected_unit)
    unit_price: Any = entry.get("unit_price_usd")
    by_res = entry.get("by_resolution")
    if resolution and isinstance(by_res, dict):
        if resolution in by_res:
            unit_price = by_res[resolution]
        else:
            return CostEstimate(
                estimated_usd=None,
                provider=provider,
                model=model,
                unit=unit,
                quantity=quantity,
                unit_price_usd=None,
                reason=f"no pricing configured for {key!r} at resolution {resolution!r}",
            )
    if isinstance(unit_price, bool) or not isinstance(unit_price, (int, float)) or not math.isfinite(unit_price):
        return CostEstimate(
            estimated_usd=None,
            provider=provider,
            model=model,
            unit=unit,
            quantity=quantity,
            unit_price_usd=None,
            reason=f"invalid pricing entry for {key!r}",
        )
    if unit_price < 0:
        return CostEstimate(
            estimated_usd=None,
            provider=provider,
            model=model,
            unit=unit,
            quantity=quantity,
            unit_price_usd=None,
            reason=f"negative unit price configured for {key!r}",
        )
    effective_qty = 1.0 if unit in ("run", "image") else quantity
    if effective_qty is None or not math.isfinite(effective_qty) or effective_qty < 0:
        return CostEstimate(
            estimated_usd=None,
            provider=provider,
            model=model,
            unit=unit,
            quantity=None,
            unit_price_usd=float(unit_price),
            reason=f"could not measure {unit} quantity before run for {key!r}",
        )
    estimated = round(float(effective_qty) * float(unit_price), 6)
    return CostEstimate(
        estimated_usd=estimated,
        provider=provider,
        model=model,
        unit=unit,
        quantity=round(float(effective_qty), 6),
        unit_price_usd=float(unit_price),
        reason=None,
    )


@dataclass
class GenerationRequest:
    """Persisted reservation / settlement record for a single paid provider call."""

    request_id: str
    what: str
    provider: str
    model: str
    reserved_usd: float
    status: RequestStatus = "reserved"
    settled_usd: float | None = None
    provider_request_id: str | None = None
    reason: str | None = None
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "what": self.what,
            "provider": self.provider,
            "model": self.model,
            "reserved_usd": self.reserved_usd,
            "settled_usd": self.settled_usd,
            "status": self.status,
            "provider_request_id": self.provider_request_id,
            "reason": self.reason,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> GenerationRequest:
        return cls(
            request_id=str(data["request_id"]),
            what=str(data.get("what") or ""),
            provider=str(data.get("provider") or ""),
            model=str(data.get("model") or ""),
            reserved_usd=float(data.get("reserved_usd") or 0.0),
            status=data.get("status", "reserved"),
            settled_usd=float(data["settled_usd"]) if data.get("settled_usd") is not None else None,
            provider_request_id=data.get("provider_request_id"),
            reason=data.get("reason"),
            created_at=str(data.get("created_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
        )


class CostBudget:
    """Running USD budget for paid media requests (Replicate, fal) with optional persisted reservation ledger."""

    def __init__(self, max_usd: float, *, ledger_path: Path | None = None) -> None:
        self._max_usd = float(max_usd)
        self._direct_spent_usd = 0.0
        self._ledger_path = Path(ledger_path) if ledger_path is not None else None
        self._requests: dict[str, GenerationRequest] = {}
        if self._ledger_path is not None and self._ledger_path.is_file():
            self._load_ledger()

    @property
    def max_usd(self) -> float:
        return self._max_usd

    @property
    def ledger_path(self) -> Path | None:
        return self._ledger_path

    @property
    def requests(self) -> list[GenerationRequest]:
        return list(self._requests.values())

    @property
    def spent_usd(self) -> float:
        """Settled spend across direct charges and settled reservations."""
        settled = sum(
            req.settled_usd
            for req in self._requests.values()
            if req.status == "settled" and req.settled_usd is not None
        )
        return self._direct_spent_usd + settled

    @property
    def reserved_usd(self) -> float:
        """Outstanding funds held by active (`reserved`) or un-reconciled (`uncertain`) requests."""
        return sum(req.reserved_usd for req in self._requests.values() if req.status in ("reserved", "uncertain"))

    @property
    def committed_usd(self) -> float:
        """Total budget currently committed (`spent_usd + reserved_usd`)."""
        return self.spent_usd + self.reserved_usd

    def can_afford(self, usd: float) -> bool:
        return self.committed_usd + usd <= self._max_usd + 1e-12

    def charge(self, usd: float, what: str) -> None:
        if not self.can_afford(usd):
            raise ProviderError(
                f"cost budget exceeded for {what}: would spend {self.committed_usd + usd:.6f} USD"
                f" of {self._max_usd:.6f} USD",
                retryable=False,
            )
        self._direct_spent_usd += usd
        self._persist()

    def reserve(
        self,
        usd: float,
        *,
        what: str,
        provider: str,
        model: str,
        request_id: str | None = None,
    ) -> GenerationRequest:
        """Reserve `usd` against the budget and persist the `GenerationRequest` before dispatching HTTP."""
        amount = round(float(usd), 6)
        if amount < 0 or not math.isfinite(amount):
            raise ProviderError(f"invalid reservation amount {usd!r} for {what}", retryable=False)
        rid = request_id or f"gen_{uuid.uuid4().hex}"
        if rid in self._requests:
            return self._requests[rid]
        if not self.can_afford(amount):
            raise ProviderError(
                f"cost budget exceeded for {what}: would spend {self.committed_usd + amount:.6f} USD"
                f" of {self._max_usd:.6f} USD",
                retryable=False,
            )
        now = _now_iso()
        req = GenerationRequest(
            request_id=rid,
            what=what,
            provider=provider,
            model=model,
            reserved_usd=amount,
            status="reserved",
            created_at=now,
            updated_at=now,
        )
        self._requests[rid] = req
        self._persist()
        return req

    def settle(
        self,
        request_id: str,
        *,
        actual_usd: float | None = None,
        provider_request_id: str | None = None,
    ) -> GenerationRequest:
        """Reconcile a reserved/uncertain request to its settled spend and persist atomically."""
        req = self._get_request(request_id)
        settled = round(float(req.reserved_usd if actual_usd is None else actual_usd), 6)
        req.status = "settled"
        req.settled_usd = settled
        if provider_request_id is not None:
            req.provider_request_id = provider_request_id
        req.updated_at = _now_iso()
        self._persist()
        return req

    def release(self, request_id: str, *, reason: str = "") -> GenerationRequest:
        """Release a reservation when the provider call failed cleanly before incurring charges."""
        req = self._get_request(request_id)
        req.status = "released"
        req.settled_usd = 0.0
        req.reason = reason or req.reason
        req.updated_at = _now_iso()
        self._persist()
        return req

    def mark_uncertain(
        self,
        request_id: str,
        *,
        reason: str = "",
        provider_request_id: str | None = None,
    ) -> GenerationRequest:
        """Keep funds reserved for an ambiguous/interrupted request until reconciled."""
        req = self._get_request(request_id)
        req.status = "uncertain"
        req.reason = reason or req.reason
        if provider_request_id is not None:
            req.provider_request_id = provider_request_id
        req.updated_at = _now_iso()
        self._persist()
        return req

    def _get_request(self, request_id: str) -> GenerationRequest:
        if request_id not in self._requests:
            raise KeyError(f"unknown generation request id: {request_id}")
        return self._requests[request_id]

    def _load_ledger(self) -> None:
        assert self._ledger_path is not None
        raw = json.loads(self._ledger_path.read_text(encoding="utf-8"))
        self._direct_spent_usd = float(raw.get("direct_spent_usd") or 0.0)
        self._requests = {rid: GenerationRequest.from_dict(item) for rid, item in (raw.get("requests") or {}).items()}

    def _persist(self) -> None:
        if self._ledger_path is None:
            return
        _atomic_write_json(
            self._ledger_path,
            {
                "version": 1,
                "max_usd": self._max_usd,
                "direct_spent_usd": round(self._direct_spent_usd, 6),
                "spent_usd": self.spent_usd,
                "reserved_usd": self.reserved_usd,
                "committed_usd": self.committed_usd,
                "requests": {rid: req.to_dict() for rid, req in self._requests.items()},
            },
        )


class FallbackMediaProvider:
    """Tries the primary provider, then the secondary one with identical arguments."""

    def __init__(self, primary: Any, secondary: Any) -> None:
        self._primary = primary
        self._secondary = secondary
        self.name = f"{primary.name}+{secondary.name}"

    def fetch(self, query: str, index: int, out_dir: Path, width: int, height: int) -> MediaResult:
        return self.fetch_with(lambda provider: provider.fetch(query, index, out_dir, width, height))

    def fetch_with(self, request: Callable[[MediaProvider], MediaResult]) -> MediaResult:
        """Try each provider with its own request, preserving the configured fallback order."""

        def attempt(provider):
            return provider.fetch_with(request) if isinstance(provider, FallbackMediaProvider) else request(provider)

        try:
            return attempt(self._primary)
        except ProviderError as exc:
            logging.getLogger(__name__).warning(
                "primary provider %s failed (%s); falling back to %s",
                self._primary.name,
                exc,
                self._secondary.name,
            )
            return attempt(self._secondary)
