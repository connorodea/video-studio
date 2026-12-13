"""Persistent per-job and per-tenant USD budget, reservations, provider request tracking, and reconciliation.

Extends the existing `CostBudget` and shares the existing `agent_ledger` table (`entry_kind="provider"`) and
`video_studio.agent.budget` money primitives (`MICROS`, `month_start`, `ReconcileRefused`) — no parallel cost table.

Every paid provider call follows a crash-safe lifecycle:
1. `reserve()` commits a `reserved` row under DB locks before any external HTTP call leaves the process.
   Concurrent workers sharing a job or tenant cap are serialized by Postgres advisory + row locks (`FOR UPDATE`).
2. `record_request()` persists the external `provider_request_id` (and status/result URLs) as soon as the provider
   accepts the call, before polling or downloading.
3. `settle()` records the confirmed actual charge (`state="settled"`), replacing the worst-case reservation.
4. `release()` zeros out a reservation (`state="released"`) ONLY when the provider refused work before billing.
5. `mark_uncertain()` leaves `reserved_micros` counting fail-closed until reconciled.
6. On retries or worker restarts, calling `reserve()` with the same `(tenant_id, idempotency_key)` reuses the
   existing reservation instead of double-reserving or double-billing; `reconcile_reservation()` resolves unknown
   outcomes against the provider before any retry can bill again.
"""

from __future__ import annotations

import hashlib
import logging
import math
import threading
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from video_studio.agent import budget as agent_budget
from video_studio.agent import costs as agent_costs
from video_studio.config import Settings
from video_studio.db import AgentLedgerEntry, Job, Tenant, session_scope, utcnow
from video_studio.observability import (
    audit,
    provider_budget_overage_usd_total,
    provider_budget_overages_total,
)
from video_studio.providers.base import MediaProvider, MediaResult, ProviderError

MICROS = agent_budget.MICROS
ReconcileRefused = agent_budget.ReconcileRefused
month_start = agent_budget.month_start

PROVIDER_ENTRY_KIND = "provider"
_PROVIDER_GLOBAL_LOCK_KEY = 0x5653_5042  # "VSPB": deployment-wide provider cap lock key


class BudgetCapExceeded(ProviderError):
    """Aggregate per-job, per-tenant, or deployment USD cap would be exceeded."""

    def __init__(self, message: str, *, scope: str = "job") -> None:
        super().__init__(message, retryable=False)
        self.scope = scope


class BudgetConfigurationError(ProviderError):
    """Invalid persistence/locking configuration for enforced budget caps (e.g. caps enabled on SQLite)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, retryable=False)


class ReservationNotFound(Exception):
    """Reservation does not exist or does not belong to this tenant."""


@dataclass(frozen=True)
class Reservation:
    """Snapshot of a persisted (or in-memory) budget reservation."""

    entry_id: uuid.UUID | None
    idempotency_key: str
    state: str
    reserved_micros: int
    actual_micros: int | None = None
    provider: str | None = None
    model: str | None = None
    operation: str | None = None
    provider_request_id: str | None = None
    provider_meta: dict[str, Any] | None = None
    attempts: int = 1
    note: str | None = None
    reused: bool = False

    @property
    def reserved_usd(self) -> float:
        return self.reserved_micros / MICROS

    @property
    def actual_usd(self) -> float | None:
        return None if self.actual_micros is None else self.actual_micros / MICROS

    @property
    def charged_micros(self) -> int:
        if self.state == "settled":
            return int(self.actual_micros or 0)
        if self.state == "released":
            return 0
        return self.reserved_micros

    @property
    def charged_usd(self) -> float:
        return self.charged_micros / MICROS


@dataclass(frozen=True)
class ReconcileOutcome:
    """Result of probing an external provider for an interrupted or uncertain reservation."""

    status: Literal["succeeded", "failed_unbilled", "in_progress", "unknown"]
    actual_usd: float | None = None
    provider_request_id: str | None = None
    provider_meta: dict[str, Any] | None = None
    payload: Any = None
    note: str = ""


def to_micros_ceil(usd: float | Decimal) -> int:
    """Convert non-negative USD to whole millionths of a dollar, rounding up so caps never drift under."""
    if isinstance(usd, bool):
        raise ValueError("USD amount must be numeric")
    if isinstance(usd, float) and (math.isnan(usd) or math.isinf(usd)):
        raise ValueError("USD amount must be finite")
    try:
        dec = usd if isinstance(usd, Decimal) else Decimal(str(usd))
    except InvalidOperation as exc:
        raise ValueError("invalid USD amount") from exc
    if not dec.is_finite() or dec < 0:
        raise ValueError("USD amount must be finite and non-negative")
    return int((dec * MICROS).to_integral_value(rounding=ROUND_CEILING))


def _tenant_lock_key(tenant_id: uuid.UUID) -> int:
    digest = hashlib.blake2b(b"vs-provider-budget:" + tenant_id.bytes, digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


def _is_postgres(db: Session) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


def _lock_scope(
    db: Session,
    tenant_id: uuid.UUID,
    job_id: uuid.UUID | None,
    *,
    lock_deployment: bool,
    require_caps_lock: bool = False,
) -> None:
    """Serialize budget check+insert in deterministic order (deployment -> tenant -> job) so deadlocks cannot occur.

    Fails closed with `BudgetConfigurationError` whenever tenant or deployment caps are enabled on a non-PostgreSQL
    SQLAlchemy dialect (such as SQLite), allowing non-PostgreSQL dialects only when those caps are explicitly disabled
    for isolated unit tests.
    """
    if not _is_postgres(db):
        if require_caps_lock or lock_deployment:
            bind = db.get_bind()
            dialect = bind.dialect.name if bind is not None else "unknown"
            raise BudgetConfigurationError(
                f"persistent tenant/deployment caps require PostgreSQL advisory/row locks "
                f"(got SQLAlchemy dialect {dialect!r}); disable tenant/deployment caps for non-PostgreSQL unit tests"
            )
        return
    if lock_deployment:
        db.execute(select(func.pg_advisory_xact_lock(_PROVIDER_GLOBAL_LOCK_KEY)))
    db.execute(select(func.pg_advisory_xact_lock(_tenant_lock_key(tenant_id))))
    db.execute(select(Tenant.id).where(Tenant.id == tenant_id).with_for_update()).scalar_one_or_none()
    if job_id is not None:
        db.execute(
            select(Job.id).where(Job.id == job_id, Job.tenant_id == tenant_id).with_for_update()
        ).scalar_one_or_none()


def _charged_expr() -> ColumnElement[int]:
    entry = AgentLedgerEntry
    return func.coalesce(
        func.sum(
            case(
                (entry.state == "settled", entry.actual_micros),
                (entry.state == "released", 0),
                else_=entry.reserved_micros,
            )
        ),
        0,
    )


def job_charged_micros(db: Session, tenant_id: uuid.UUID, job_id: uuid.UUID) -> int:
    """Aggregate provider spend for one job (settled actuals + open/uncertain fail-closed reservations)."""
    return int(
        db.scalar(
            select(_charged_expr()).where(
                AgentLedgerEntry.entry_kind == PROVIDER_ENTRY_KIND,
                AgentLedgerEntry.tenant_id == tenant_id,
                AgentLedgerEntry.job_id == job_id,
            )
        )
        or 0
    )


def tenant_charged_micros(db: Session, tenant_id: uuid.UUID, now: datetime) -> int:
    """Aggregate provider spend for one tenant in the current UTC calendar month."""
    start, end = agent_costs.month_range(now.strftime("%Y-%m"), now)
    return int(
        db.scalar(
            select(_charged_expr()).where(
                AgentLedgerEntry.entry_kind == PROVIDER_ENTRY_KIND,
                AgentLedgerEntry.tenant_id == tenant_id,
                AgentLedgerEntry.created_at >= start,
                AgentLedgerEntry.created_at < end,
            )
        )
        or 0
    )


def deployment_charged_micros(db: Session, now: datetime) -> int:
    """Aggregate provider spend across the whole deployment in the UTC calendar month of `now`."""
    start, end = agent_costs.month_range(now.strftime("%Y-%m"), now)
    return int(
        db.scalar(
            select(_charged_expr()).where(
                AgentLedgerEntry.entry_kind == PROVIDER_ENTRY_KIND,
                AgentLedgerEntry.created_at >= start,
                AgentLedgerEntry.created_at < end,
            )
        )
        or 0
    )


def _to_reservation(entry: AgentLedgerEntry, *, reused: bool = False) -> Reservation:
    return Reservation(
        entry_id=entry.id,
        idempotency_key=entry.idempotency_key or str(entry.id),
        state=entry.state,
        reserved_micros=int(entry.reserved_micros),
        actual_micros=None if entry.actual_micros is None else int(entry.actual_micros),
        provider=entry.provider,
        model=entry.model,
        operation=entry.operation,
        provider_request_id=entry.provider_request_id or entry.provider_message_id,
        provider_meta=dict(entry.provider_meta) if isinstance(entry.provider_meta, dict) else None,
        attempts=int(entry.attempts or 1),
        note=entry.note,
        reused=reused,
    )


def _merge_meta(existing: dict[str, Any] | None, extra: dict[str, Any] | None) -> dict[str, Any] | None:
    if extra is None:
        return existing
    merged = dict(existing or {})
    merged.update(extra)
    return merged


def _stale_cutoff(now: datetime, stale_after_s: int) -> datetime:
    return now - timedelta(seconds=stale_after_s)


def _entry_is_stale(entry: AgentLedgerEntry, now: datetime, stale_after_s: int) -> bool:
    if entry.state != "reserved":
        return False
    ref = entry.updated_at or entry.created_at
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=now.tzinfo)
    return ref < _stale_cutoff(now, stale_after_s)


class CostBudget:
    """Running USD budget for paid provider requests (Replicate, fal, OpenRouter, director).

    When `tenant_id` is supplied, every reservation, request ID, settlement, release, and reconciliation is
    persisted atomically in `agent_ledger` (`entry_kind="provider"`) under database locks, enforcing aggregate
    per-job and per-tenant caps across retries, restarts, and concurrent workers.

    When `tenant_id` is None (standalone offline unit tests), keeps the existing lightweight in-memory behavior
    while supporting the same reservation/idempotency API.
    """

    def __init__(
        self,
        max_usd: float,
        *,
        tenant_id: uuid.UUID | None = None,
        job_id: uuid.UUID | None = None,
        tenant_max_usd: float | None = None,
        deployment_max_usd: float | None = None,
        provider: str = "provider",
        model: str = "unknown",
        price_version: str = "configured-v1",
        stale_after_s: int = 600,
        session_factory: Callable[[], AbstractContextManager[Session]] | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._max_usd = float(max_usd)
        self._max_micros = to_micros_ceil(self._max_usd)
        self._tenant_id = tenant_id
        self._job_id = job_id
        self._tenant_max_usd = None if tenant_max_usd is None else float(tenant_max_usd)
        self._tenant_max_micros = None if tenant_max_usd is None else to_micros_ceil(tenant_max_usd)
        self._deployment_max_usd = None if deployment_max_usd is None else float(deployment_max_usd)
        self._deployment_max_micros = None if deployment_max_usd is None else to_micros_ceil(deployment_max_usd)
        self._provider = provider
        self._model = model
        self._price_version = price_version
        self._stale_after_s = stale_after_s
        self._session_factory = session_factory or session_scope
        self._clock = clock
        # In-memory fallback state ONLY used when tenant_id is None (standalone unit tests without DB).
        self._mem_lock = threading.Lock()
        self._mem_entries: dict[str, Reservation] = {}
        self._mem_exact: dict[str, Decimal] = {}
        self._mem_order: list[str] = []

    @classmethod
    def for_job(
        cls,
        settings: Settings,
        max_usd: float,
        *,
        tenant_id: uuid.UUID | None,
        job_id: uuid.UUID | None,
        provider: str,
        model: str = "unknown",
        price_version: str = "configured-v1",
        session_factory: Callable[[], AbstractContextManager[Session]] | None = None,
    ) -> CostBudget:
        return cls(
            max_usd,
            tenant_id=tenant_id,
            job_id=job_id,
            tenant_max_usd=settings.provider_tenant_monthly_budget_usd,
            deployment_max_usd=settings.provider_monthly_budget_usd,
            provider=provider,
            model=model,
            price_version=price_version,
            stale_after_s=settings.provider_reservation_stale_seconds,
            session_factory=session_factory,
        )

    @property
    def persistent(self) -> bool:
        return self._tenant_id is not None

    @property
    def tenant_id(self) -> uuid.UUID | None:
        return self._tenant_id

    @property
    def job_id(self) -> uuid.UUID | None:
        return self._job_id

    @property
    def max_usd(self) -> float:
        return self._max_usd

    @property
    def tenant_max_usd(self) -> float | None:
        return self._tenant_max_usd

    def make_key(self, *parts: object) -> str:
        """Build a deterministic idempotency key scoped to this job when present."""
        prefix = f"job:{self._job_id}" if self._job_id is not None else "run"
        raw = ":".join([prefix, *(str(p) for p in parts if p is not None)])
        if len(raw) <= 160:
            return raw
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
        return f"{raw[:120]}:{digest}"

    @property
    def spent_usd(self) -> float:
        if not self.persistent:
            with self._mem_lock:
                return float(sum(self._mem_exact.values(), Decimal(0)))
        assert self._tenant_id is not None
        with self._session_factory() as db:
            if self._job_id is not None:
                micros = job_charged_micros(db, self._tenant_id, self._job_id)
            else:
                micros = tenant_charged_micros(db, self._tenant_id, self._clock())
        return round(micros / MICROS, 6)

    def can_afford(self, usd: float) -> bool:
        amount = to_micros_ceil(usd)
        if not self.persistent:
            exact = Decimal(str(usd))
            with self._mem_lock:
                spent = sum(self._mem_exact.values(), Decimal(0))
                return spent + exact <= Decimal(str(self._max_usd))
        assert self._tenant_id is not None
        now = self._clock()
        with self._session_factory() as db:
            if self._job_id is not None:
                if job_charged_micros(db, self._tenant_id, self._job_id) + amount > self._max_micros:
                    return False
            if self._tenant_max_micros is not None:
                if tenant_charged_micros(db, self._tenant_id, now) + amount > self._tenant_max_micros:
                    return False
            if self._deployment_max_micros is not None:
                if deployment_charged_micros(db, now) + amount > self._deployment_max_micros:
                    return False
        return True

    def _check_caps_locked(
        self,
        db: Session,
        amount_micros: int,
        what: str,
        now: datetime,
    ) -> None:
        assert self._tenant_id is not None
        if amount_micros <= 0:
            return
        if self._job_id is not None:
            job_used = job_charged_micros(db, self._tenant_id, self._job_id)
            if job_used + amount_micros > self._max_micros:
                raise BudgetCapExceeded(
                    f"cost budget exceeded for {what}: would spend {(job_used + amount_micros) / MICROS:.6f} USD"
                    f" of {self._max_usd:.6f} USD",
                    scope="job",
                )
        if self._tenant_max_micros is not None:
            tenant_used = tenant_charged_micros(db, self._tenant_id, now)
            if tenant_used + amount_micros > self._tenant_max_micros:
                raise BudgetCapExceeded(
                    f"tenant monthly cost budget exceeded for {what}: would spend "
                    f"{(tenant_used + amount_micros) / MICROS:.6f} USD of {self._tenant_max_usd:.6f} USD",
                    scope="tenant",
                )
        if self._deployment_max_micros is not None:
            dep_used = deployment_charged_micros(db, now)
            if dep_used + amount_micros > self._deployment_max_micros:
                raise BudgetCapExceeded(
                    f"deployment monthly cost budget exceeded for {what}: would spend "
                    f"{(dep_used + amount_micros) / MICROS:.6f} USD of {self._deployment_max_usd:.6f} USD",
                    scope="deployment",
                )

    def _cap_breaches_locked(
        self,
        db: Session,
        delta_micros: int,
        now: datetime,
    ) -> list[dict[str, Any]]:
        """Return every cap scope (`job`, `tenant`, `deployment`) exceeded by `delta_micros` under `_lock_scope`."""
        assert self._tenant_id is not None
        if delta_micros <= 0:
            return []
        breaches: list[dict[str, Any]] = []
        if self._job_id is not None:
            job_used = job_charged_micros(db, self._tenant_id, self._job_id)
            projected = job_used + delta_micros
            if projected > self._max_micros:
                breaches.append(
                    {
                        "scope": "job",
                        "cap_micros": self._max_micros,
                        "projected_micros": projected,
                        "overage_micros": min(delta_micros, projected - self._max_micros),
                    }
                )
        if self._tenant_max_micros is not None:
            tenant_used = tenant_charged_micros(db, self._tenant_id, now)
            projected = tenant_used + delta_micros
            if projected > self._tenant_max_micros:
                breaches.append(
                    {
                        "scope": "tenant",
                        "cap_micros": self._tenant_max_micros,
                        "projected_micros": projected,
                        "overage_micros": min(delta_micros, projected - self._tenant_max_micros),
                    }
                )
        if self._deployment_max_micros is not None:
            dep_used = deployment_charged_micros(db, now)
            projected = dep_used + delta_micros
            if projected > self._deployment_max_micros:
                breaches.append(
                    {
                        "scope": "deployment",
                        "cap_micros": self._deployment_max_micros,
                        "projected_micros": projected,
                        "overage_micros": min(delta_micros, projected - self._deployment_max_micros),
                    }
                )
        return breaches

    def reserve(
        self,
        usd: float,
        what: str,
        *,
        idempotency_key: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        input_hash: str | None = None,
    ) -> Reservation:
        """Atomically reserve `usd` before a provider call, or reuse an existing reservation for `idempotency_key`."""
        amount_micros = to_micros_ceil(usd)
        prov = (provider or self._provider)[:48]
        mdl = (model or self._model)[:100]
        op_name = what[:128]
        if not self.persistent:
            return self._reserve_memory(Decimal(str(usd)), amount_micros, op_name, idempotency_key, prov, mdl)

        assert self._tenant_id is not None
        now = self._clock()
        key = idempotency_key[:160] if idempotency_key else None

        with self._session_factory() as db:
            _lock_scope(
                db,
                self._tenant_id,
                self._job_id,
                lock_deployment=self._deployment_max_micros is not None,
                require_caps_lock=self._tenant_max_micros is not None or self._deployment_max_micros is not None,
            )
            if key is not None:
                existing = db.execute(
                    select(AgentLedgerEntry)
                    .where(
                        AgentLedgerEntry.tenant_id == self._tenant_id,
                        AgentLedgerEntry.idempotency_key == key,
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                if existing is not None:
                    if self._job_id is not None and existing.job_id is not None and existing.job_id != self._job_id:
                        raise ProviderError(
                            f"idempotency conflict for {what}: key belongs to another job",
                            retryable=False,
                        )
                    if input_hash is not None and existing.input_hash is not None and existing.input_hash != input_hash:
                        raise ProviderError(
                            f"idempotency conflict for {what}: request inputs changed",
                            retryable=False,
                        )
                    if existing.state == "settled":
                        return _to_reservation(existing, reused=True)
                    if existing.state == "uncertain":
                        return _to_reservation(existing, reused=True)
                    if existing.state == "reserved":
                        if existing.provider_request_id or existing.provider_message_id:
                            return _to_reservation(existing, reused=True)
                        delta = amount_micros - int(existing.reserved_micros)
                        if delta > 0:
                            self._check_caps_locked(db, delta, what, now)
                            existing.reserved_micros = amount_micros
                        existing.attempts = int(existing.attempts or 1) + 1
                        existing.updated_at = now
                        db.flush()
                        return _to_reservation(existing, reused=True)
                    if existing.state == "released":
                        self._check_caps_locked(db, amount_micros, what, now)
                        existing.state = "reserved"
                        existing.reserved_micros = amount_micros
                        existing.actual_micros = None
                        existing.settled_at = None
                        existing.note = None
                        existing.attempts = int(existing.attempts or 1) + 1
                        existing.updated_at = now
                        db.flush()
                        return _to_reservation(existing, reused=False)

            self._check_caps_locked(db, amount_micros, what, now)
            entry = AgentLedgerEntry(
                entry_kind=PROVIDER_ENTRY_KIND,
                tenant_id=self._tenant_id,
                job_id=self._job_id,
                state="reserved",
                provider=prov,
                operation=op_name,
                idempotency_key=key,
                input_hash=input_hash[:64] if input_hash else None,
                model=mdl,
                price_version=self._price_version[:64],
                reserved_micros=amount_micros,
                attempts=1,
                created_at=now,
                updated_at=now,
            )
            db.add(entry)
            db.flush()
            return _to_reservation(entry, reused=False)

    def _reserve_memory(
        self,
        exact_usd: Decimal,
        amount_micros: int,
        op_name: str,
        idempotency_key: str | None,
        prov: str,
        mdl: str,
    ) -> Reservation:
        key = idempotency_key or f"mem:{len(self._mem_order)}:{uuid.uuid4().hex[:8]}"
        max_dec = Decimal(str(self._max_usd))
        with self._mem_lock:
            existing = self._mem_entries.get(key)
            if existing is not None:
                if existing.state in ("settled", "uncertain"):
                    return Reservation(**{**existing.__dict__, "reused": True})
                if existing.state == "reserved":
                    if existing.provider_request_id:
                        return Reservation(**{**existing.__dict__, "reused": True})
                    prev_exact = self._mem_exact.get(key, Decimal(0))
                    delta = exact_usd - prev_exact
                    spent = sum(self._mem_exact.values(), Decimal(0))
                    if delta > 0 and spent + delta > max_dec:
                        raise BudgetCapExceeded(
                            f"cost budget exceeded for {op_name}: would spend {float(spent + delta):.6f} USD"
                            f" of {self._max_usd:.6f} USD",
                            scope="job",
                        )
                    updated = Reservation(
                        **{
                            **existing.__dict__,
                            "reserved_micros": max(existing.reserved_micros, amount_micros),
                            "attempts": existing.attempts + 1,
                            "reused": True,
                        }
                    )
                    self._mem_entries[key] = updated
                    self._mem_exact[key] = max(prev_exact, exact_usd)
                    return updated
                # released -> re-reserve
                spent = sum(self._mem_exact.values(), Decimal(0))
                if exact_usd > 0 and spent + exact_usd > max_dec:
                    raise BudgetCapExceeded(
                        f"cost budget exceeded for {op_name}: would spend {float(spent + exact_usd):.6f} USD"
                        f" of {self._max_usd:.6f} USD",
                        scope="job",
                    )
                updated = Reservation(
                    **{
                        **existing.__dict__,
                        "state": "reserved",
                        "reserved_micros": amount_micros,
                        "actual_micros": None,
                        "note": None,
                        "attempts": existing.attempts + 1,
                        "reused": True,
                    }
                )
                self._mem_entries[key] = updated
                self._mem_exact[key] = exact_usd
                return updated

            spent = sum(self._mem_exact.values(), Decimal(0))
            if exact_usd > 0 and spent + exact_usd > max_dec:
                raise BudgetCapExceeded(
                    f"cost budget exceeded for {op_name}: would spend {float(spent + exact_usd):.6f} USD"
                    f" of {self._max_usd:.6f} USD",
                    scope="job",
                )
            res = Reservation(
                entry_id=None,
                idempotency_key=key,
                state="reserved",
                reserved_micros=amount_micros,
                provider=prov,
                model=mdl,
                operation=op_name,
                attempts=1,
                reused=False,
            )
            self._mem_entries[key] = res
            self._mem_exact[key] = exact_usd
            self._mem_order.append(key)
            return res

    def charge(
        self,
        usd: float,
        what: str,
        *,
        idempotency_key: str | None = None,
        provider: str | None = None,
        model: str | None = None,
    ) -> Reservation:
        """Reserve (and in legacy callers, account for) `usd` against the cap before sending a request."""
        return self.reserve(usd, what, idempotency_key=idempotency_key, provider=provider, model=model)

    def record_request(
        self,
        reservation: Reservation,
        provider_request_id: str,
        *,
        provider_meta: dict[str, Any] | None = None,
    ) -> Reservation:
        """Persist the external provider's request/prediction ID immediately upon dispatch."""
        req_id = provider_request_id[:160]
        if not self.persistent or reservation.entry_id is None:
            with self._mem_lock:
                cur = self._mem_entries.get(reservation.idempotency_key, reservation)
                updated = Reservation(
                    **{
                        **cur.__dict__,
                        "provider_request_id": req_id,
                        "provider_meta": _merge_meta(cur.provider_meta, provider_meta),
                    }
                )
                self._mem_entries[reservation.idempotency_key] = updated
                return updated

        assert self._tenant_id is not None
        now = self._clock()
        with self._session_factory() as db:
            entry = db.execute(
                select(AgentLedgerEntry)
                .where(
                    AgentLedgerEntry.id == reservation.entry_id,
                    AgentLedgerEntry.tenant_id == self._tenant_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if entry is None:
                raise ReservationNotFound("reservation not found for tenant")
            entry.provider_request_id = req_id
            entry.provider_message_id = req_id[:100]
            entry.provider_meta = _merge_meta(entry.provider_meta, provider_meta)
            entry.updated_at = now
            db.flush()
            return _to_reservation(entry, reused=reservation.reused)

    def settle(
        self,
        reservation: Reservation,
        actual_usd: float,
        *,
        provider_request_id: str | None = None,
        provider_meta: dict[str, Any] | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        note: str | None = None,
    ) -> Reservation:
        """Record the confirmed charge for a reservation, replacing its worst-case hold."""
        actual_micros = to_micros_ceil(actual_usd)
        if not self.persistent or reservation.entry_id is None:
            with self._mem_lock:
                cur = self._mem_entries.get(reservation.idempotency_key, reservation)
                if cur.state == "settled":
                    return cur
                updated = Reservation(
                    **{
                        **cur.__dict__,
                        "state": "settled",
                        "actual_micros": actual_micros,
                        "provider_request_id": provider_request_id or cur.provider_request_id,
                        "provider_meta": _merge_meta(cur.provider_meta, provider_meta),
                        "note": note[:100] if note else cur.note,
                    }
                )
                self._mem_entries[reservation.idempotency_key] = updated
                self._mem_exact[reservation.idempotency_key] = Decimal(str(actual_usd))
                return updated

        assert self._tenant_id is not None
        now = self._clock()
        breaches: list[dict[str, Any]] = []
        entry_id_str = ""
        provider_label = self._provider
        model_label = self._model
        operation_label = "settlement"
        reserved_micros_val = 0
        delta = 0
        with self._session_factory() as db:
            _lock_scope(
                db,
                self._tenant_id,
                self._job_id,
                lock_deployment=self._deployment_max_micros is not None,
                require_caps_lock=self._tenant_max_micros is not None or self._deployment_max_micros is not None,
            )
            entry = db.execute(
                select(AgentLedgerEntry)
                .where(
                    AgentLedgerEntry.id == reservation.entry_id,
                    AgentLedgerEntry.tenant_id == self._tenant_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if entry is None:
                raise ReservationNotFound("reservation not found for tenant")
            if entry.state == "settled":
                return _to_reservation(entry, reused=reservation.reused)
            delta = actual_micros - _to_reservation(entry).charged_micros
            reserved_micros_val = int(entry.reserved_micros)
            provider_label = (entry.provider or self._provider or "provider")[:48]
            model_label = entry.model
            operation_label = entry.operation or "settlement"
            entry_id_str = str(entry.id)
            if delta > 0:
                breaches = self._cap_breaches_locked(db, delta, now)
            if provider_meta is not None:
                entry.provider_meta = _merge_meta(entry.provider_meta, provider_meta)
            if breaches:
                primary = breaches[0]
                overage_by_scope = {
                    b["scope"]: {
                        "cap_usd": round(b["cap_micros"] / MICROS, 6),
                        "projected_usd": round(b["projected_micros"] / MICROS, 6),
                        "overage_usd": round(b["overage_micros"] / MICROS, 6),
                    }
                    for b in breaches
                }
                scopes = [b["scope"] for b in breaches]
                primary_summary = (
                    f"{primary['scope']} cost budget exceeded for {operation_label}: "
                    f"settled to {primary['projected_micros'] / MICROS:.6f} USD "
                    f"of {primary['cap_micros'] / MICROS:.6f} USD"
                )
                overage_meta: dict[str, Any] = {
                    "cap_overage": primary_summary,
                    "cap_scope": primary["scope"],
                    "cap_scopes": scopes,
                    "overage_usd": round(primary["overage_micros"] / MICROS, 6),
                    "cap_overages": overage_by_scope,
                    "cap_exhausted": True,
                }
                if "tenant" in scopes:
                    overage_meta["tenant_cap_exhausted"] = True
                if "deployment" in scopes:
                    overage_meta["deployment_cap_exhausted"] = True
                entry.provider_meta = _merge_meta(entry.provider_meta, overage_meta)
            entry.state = "settled"
            entry.actual_micros = actual_micros
            entry.settled_at = now
            entry.updated_at = now
            if provider_request_id is not None:
                entry.provider_request_id = provider_request_id[:160]
                entry.provider_message_id = provider_request_id[:100]
            if input_tokens is not None:
                entry.input_tokens = input_tokens
            if output_tokens is not None:
                entry.output_tokens = output_tokens
            if note is not None:
                entry.note = note[:100]
            db.flush()
            settled_res = _to_reservation(entry, reused=reservation.reused)

        for breach in breaches:
            scope = breach["scope"]
            overage_usd = round(breach["overage_micros"] / MICROS, 6)
            cap_usd = round(breach["cap_micros"] / MICROS, 6)
            projected_usd = round(breach["projected_micros"] / MICROS, 6)
            provider_budget_overages_total.inc(scope=scope, provider=provider_label)
            provider_budget_overage_usd_total.inc(scope=scope, provider=provider_label, amount=overage_usd)
            logging.getLogger(__name__).error(
                "provider settlement exceeded %s cap for %s: projected=%.6f USD cap=%.6f USD overage=%.6f USD",
                scope,
                operation_label,
                projected_usd,
                cap_usd,
                overage_usd,
            )
            audit(
                "budget.settlement_overage",
                tenant_id=str(self._tenant_id),
                job_id=str(self._job_id) if self._job_id else None,
                entry_id=entry_id_str,
                provider=provider_label,
                model=model_label,
                operation=operation_label,
                scope=scope,
                reserved_usd=round(reserved_micros_val / MICROS, 6),
                actual_usd=round(actual_micros / MICROS, 6),
                delta_usd=round(delta / MICROS, 6),
                cap_usd=cap_usd,
                projected_usd=projected_usd,
                overage_usd=overage_usd,
                cap_exhausted=True,
            )
        return settled_res

    def release(self, reservation: Reservation, note: str) -> Reservation:
        """Release a reservation when the provider definitively rejected the request without billing."""
        if not self.persistent or reservation.entry_id is None:
            with self._mem_lock:
                cur = self._mem_entries.get(reservation.idempotency_key, reservation)
                if cur.state == "settled":
                    return cur
                updated = Reservation(**{**cur.__dict__, "state": "released", "actual_micros": 0, "note": note[:100]})
                self._mem_entries[reservation.idempotency_key] = updated
                self._mem_exact[reservation.idempotency_key] = Decimal(0)
                return updated

        assert self._tenant_id is not None
        now = self._clock()
        with self._session_factory() as db:
            entry = db.execute(
                select(AgentLedgerEntry)
                .where(
                    AgentLedgerEntry.id == reservation.entry_id,
                    AgentLedgerEntry.tenant_id == self._tenant_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if entry is None:
                raise ReservationNotFound("reservation not found for tenant")
            if entry.state == "settled":
                return _to_reservation(entry, reused=reservation.reused)
            entry.state = "released"
            entry.actual_micros = 0
            entry.settled_at = now
            entry.updated_at = now
            entry.note = note[:100]
            db.flush()
            return _to_reservation(entry, reused=reservation.reused)

    def mark_uncertain(
        self,
        reservation: Reservation,
        note: str,
        *,
        provider_request_id: str | None = None,
        provider_meta: dict[str, Any] | None = None,
    ) -> Reservation:
        """Mark a reservation's outcome as unknown; it stays charged fail-closed until reconciled."""
        if not self.persistent or reservation.entry_id is None:
            with self._mem_lock:
                cur = self._mem_entries.get(reservation.idempotency_key, reservation)
                if cur.state == "settled":
                    return cur
                updated = Reservation(
                    **{
                        **cur.__dict__,
                        "state": "uncertain",
                        "provider_request_id": provider_request_id or cur.provider_request_id,
                        "provider_meta": _merge_meta(cur.provider_meta, provider_meta),
                        "note": note[:100],
                    }
                )
                self._mem_entries[reservation.idempotency_key] = updated
                return updated

        assert self._tenant_id is not None
        now = self._clock()
        with self._session_factory() as db:
            entry = db.execute(
                select(AgentLedgerEntry)
                .where(
                    AgentLedgerEntry.id == reservation.entry_id,
                    AgentLedgerEntry.tenant_id == self._tenant_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if entry is None:
                raise ReservationNotFound("reservation not found for tenant")
            if entry.state == "settled":
                return _to_reservation(entry, reused=reservation.reused)
            entry.state = "uncertain"
            entry.updated_at = now
            entry.note = note[:100]
            if provider_request_id is not None:
                entry.provider_request_id = provider_request_id[:160]
                entry.provider_message_id = provider_request_id[:100]
            if provider_meta is not None:
                entry.provider_meta = _merge_meta(entry.provider_meta, provider_meta)
            db.flush()
            return _to_reservation(entry, reused=reservation.reused)

    def reconcile_reservation(
        self,
        reservation: Reservation,
        probe: Callable[[Reservation], ReconcileOutcome],
    ) -> tuple[Reservation, Any]:
        """Reconcile an existing unresolved reservation against the external provider so crashes never double-bill."""
        if reservation.state == "settled":
            return reservation, None
        outcome = probe(reservation)
        if outcome.status == "succeeded":
            actual_usd = reservation.reserved_usd if outcome.actual_usd is None else outcome.actual_usd
            settled = self.settle(
                reservation,
                actual_usd,
                provider_request_id=outcome.provider_request_id or reservation.provider_request_id,
                provider_meta=outcome.provider_meta,
                note=outcome.note or "reconciled: provider confirmed",
            )
            return settled, outcome.payload
        if outcome.status == "failed_unbilled":
            released = self.release(reservation, outcome.note or "reconciled: failed without charge")
            return released, None
        if outcome.status == "in_progress":
            updated = (
                self.record_request(
                    reservation,
                    outcome.provider_request_id or reservation.provider_request_id or "",
                    provider_meta=outcome.provider_meta,
                )
                if (outcome.provider_request_id or reservation.provider_request_id)
                else reservation
            )
            return updated, None
        self.mark_uncertain(
            reservation,
            outcome.note or "reconciliation required: unknown provider outcome",
            provider_request_id=outcome.provider_request_id,
            provider_meta=outcome.provider_meta,
        )
        raise ProviderError(
            f"reconciliation required for {reservation.operation or reservation.idempotency_key}: "
            f"{outcome.note or 'unknown provider outcome'}",
            retryable=False,
        )


# ---------- Tenant-scoped query, summary, and operator/restart reconciliation helpers ----------


def list_reservations(
    db: Session,
    tenant_id: uuid.UUID,
    *,
    job_id: uuid.UUID | None = None,
    state: str | None = None,
    provider: str | None = None,
    month: str | None = None,
    now: datetime | None = None,
    limit: int = 50,
) -> list[AgentLedgerEntry]:
    """List provider budget reservations owned by `tenant_id`, newest first."""
    query = select(AgentLedgerEntry).where(
        AgentLedgerEntry.entry_kind == PROVIDER_ENTRY_KIND,
        AgentLedgerEntry.tenant_id == tenant_id,
    )
    if job_id is not None:
        query = query.where(AgentLedgerEntry.job_id == job_id)
    if state is not None:
        query = query.where(AgentLedgerEntry.state == state)
    if provider is not None:
        query = query.where(AgentLedgerEntry.provider == provider)
    if month is not None:
        start, end = agent_costs.month_range(month, now or utcnow())
        query = query.where(AgentLedgerEntry.created_at >= start, AgentLedgerEntry.created_at < end)
    return list(db.execute(query.order_by(AgentLedgerEntry.created_at.desc()).limit(limit)).scalars())


def get_reservation(db: Session, tenant_id: uuid.UUID, entry_id: uuid.UUID) -> AgentLedgerEntry | None:
    """Return one provider ledger reservation owned by `tenant_id`, or None if missing / another tenant's."""
    return db.execute(
        select(AgentLedgerEntry).where(
            AgentLedgerEntry.id == entry_id,
            AgentLedgerEntry.entry_kind == PROVIDER_ENTRY_KIND,
            AgentLedgerEntry.tenant_id == tenant_id,
        )
    ).scalar_one_or_none()


def unresolved_provider_entries(
    db: Session,
    tenant_id: uuid.UUID,
    *,
    stale_after_s: int = 600,
    job_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> list[AgentLedgerEntry]:
    """Entries for `tenant_id` whose provider outcome is uncertain or stale-reserved, oldest first."""
    cur = now or utcnow()
    cutoff = _stale_cutoff(cur, stale_after_s)
    entry = AgentLedgerEntry
    query = select(entry).where(
        entry.entry_kind == PROVIDER_ENTRY_KIND,
        entry.tenant_id == tenant_id,
        or_(
            entry.state == "uncertain",
            and_(
                entry.state == "reserved",
                func.coalesce(entry.updated_at, entry.created_at) < cutoff,
            ),
        ),
    )
    if job_id is not None:
        query = query.where(entry.job_id == job_id)
    return list(db.execute(query.order_by(entry.created_at)).scalars())


def reconcile_entry(
    db: Session,
    tenant_id: uuid.UUID,
    entry_id: uuid.UUID,
    *,
    actual_usd: float | None = None,
    release: bool = False,
    note: str = "",
    stale_after_s: int = 600,
    now: datetime | None = None,
) -> AgentLedgerEntry:
    """Reconcile a tenant's uncertain or stale reserved provider ledger entry inside an active DB session."""
    if release and actual_usd is not None:
        raise ReconcileRefused("specify either actual_usd or release, not both")
    if not release and actual_usd is None:
        raise ReconcileRefused("actual_usd is required unless release is true")
    if actual_usd is not None:
        try:
            actual_micros = to_micros_ceil(actual_usd)
        except ValueError as exc:
            raise ReconcileRefused(str(exc)) from exc
    else:
        actual_micros = 0

    cur = now or utcnow()
    entry = db.execute(
        select(AgentLedgerEntry)
        .where(
            AgentLedgerEntry.id == entry_id,
            AgentLedgerEntry.entry_kind == PROVIDER_ENTRY_KIND,
            AgentLedgerEntry.tenant_id == tenant_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if entry is None:
        raise ReservationNotFound("no such budget reservation")
    if entry.state not in ("uncertain", "reserved"):
        raise ReconcileRefused(f"this reservation is already {entry.state}")
    if entry.state == "reserved" and not _entry_is_stale(entry, cur, stale_after_s):
        raise ReconcileRefused("this provider call may still be running; try again later")

    entry.state = "released" if release else "settled"
    entry.actual_micros = 0 if release else actual_micros
    entry.settled_at = cur
    entry.updated_at = cur
    clean_note = note.strip() or ("released" if release else "settled")
    entry.note = f"reconciled: {clean_note}"[:100]
    db.flush()
    return entry


def serialize_reservation(entry: AgentLedgerEntry) -> dict[str, Any]:
    """Canonical JSON representation of a provider budget reservation."""
    known = entry.state in ("settled", "released")
    charged_micros = int(entry.actual_micros or 0) if known else int(entry.reserved_micros)
    return {
        "id": str(entry.id),
        "tenant_id": str(entry.tenant_id) if entry.tenant_id else None,
        "job_id": str(entry.job_id) if entry.job_id else None,
        "entry_kind": entry.entry_kind,
        "state": entry.state,
        "provider": entry.provider,
        "model": entry.model,
        "operation": entry.operation,
        "idempotency_key": entry.idempotency_key,
        "provider_request_id": entry.provider_request_id or entry.provider_message_id,
        "reserved_usd": round(int(entry.reserved_micros) / MICROS, 6),
        "actual_usd": None if entry.actual_micros is None else round(int(entry.actual_micros) / MICROS, 6),
        "charged_usd": round(charged_micros / MICROS, 6),
        "estimated": not known,
        "attempts": int(entry.attempts or 1),
        "note": entry.note,
        "created_at": entry.created_at.isoformat(),
        "updated_at": entry.updated_at.isoformat() if entry.updated_at else None,
        "settled_at": entry.settled_at.isoformat() if entry.settled_at else None,
    }


def budget_summary(
    db: Session,
    settings: Settings,
    tenant_id: uuid.UUID,
    *,
    month: str | None = None,
    job_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Tenant-scoped aggregate budget status for a month (and optional job)."""
    cur = now or utcnow()
    start, end = agent_costs.month_range(month, cur)
    query = select(AgentLedgerEntry).where(
        AgentLedgerEntry.entry_kind == PROVIDER_ENTRY_KIND,
        AgentLedgerEntry.tenant_id == tenant_id,
        AgentLedgerEntry.created_at >= start,
        AgentLedgerEntry.created_at < end,
    )
    if job_id is not None:
        query = query.where(AgentLedgerEntry.job_id == job_id)
    entries = list(db.execute(query).scalars())
    settled = [e for e in entries if e.state == "settled"]
    reserved = [e for e in entries if e.state == "reserved"]
    uncertain = [e for e in entries if e.state == "uncertain"]
    released = [e for e in entries if e.state == "released"]

    settled_micros = sum(int(e.actual_micros or 0) for e in settled)
    reserved_micros = sum(int(e.reserved_micros) for e in reserved)
    uncertain_micros = sum(int(e.reserved_micros) for e in uncertain)
    charged_micros = settled_micros + reserved_micros + uncertain_micros

    tenant_cap = settings.provider_tenant_monthly_budget_usd
    remaining_tenant = None
    if tenant_cap is not None:
        tenant_total = tenant_charged_micros(db, tenant_id, start) if job_id is not None else charged_micros
        remaining_tenant = round(max(0.0, tenant_cap - tenant_total / MICROS), 6)

    stale_s = settings.provider_reservation_stale_seconds
    open_entries = unresolved_provider_entries(db, tenant_id, stale_after_s=stale_s, job_id=job_id, now=cur)
    return {
        "month": start.strftime("%Y-%m"),
        "job_id": str(job_id) if job_id else None,
        "tenant_cap_usd": tenant_cap,
        "settled_usd": round(settled_micros / MICROS, 6),
        "reserved_usd": round(reserved_micros / MICROS, 6),
        "uncertain_usd": round(uncertain_micros / MICROS, 6),
        "charged_usd": round(charged_micros / MICROS, 6),
        "remaining_tenant_usd": remaining_tenant,
        "reservations": len(entries),
        "settled_count": len(settled),
        "reserved_count": len(reserved),
        "uncertain_count": len(uncertain),
        "released_count": len(released),
        "unresolved_count": len(open_entries),
        "to_reconcile": [serialize_reservation(e) for e in open_entries],
    }


def reconcile_job_entries(
    tenant_id: uuid.UUID,
    job_id: uuid.UUID,
    probe: Callable[[Reservation], ReconcileOutcome],
    *,
    session_factory: Callable[[], AbstractContextManager[Session]] | None = None,
    stale_after_s: int = 600,
    now: datetime | None = None,
) -> list[Reservation]:
    """Reconcile all unresolved (`reserved`/`uncertain`) provider reservations for one job on worker restart."""
    factory = session_factory or session_scope
    with factory() as db:
        entries = unresolved_provider_entries(db, tenant_id, job_id=job_id, stale_after_s=stale_after_s, now=now)
        reservations = [_to_reservation(e, reused=True) for e in entries]
    if not reservations:
        return []
    budget = CostBudget(
        max_usd=0.0,
        tenant_id=tenant_id,
        job_id=job_id,
        session_factory=factory,
    )
    results: list[Reservation] = []
    for res in reservations:
        updated, _payload = budget.reconcile_reservation(res, probe)
        results.append(updated)
    return results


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
