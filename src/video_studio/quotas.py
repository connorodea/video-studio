"""Quota plans, usage accounting, and admission control.

Pure, DB-agnostic value objects and functions. The caller owns persistence of
Usage and is responsible for rolling it over at period boundaries. Billing
periods are monthly, anchored to a day of the month; anchors 29-31 clamp to
the last day of shorter months. Datetimes must be timezone-aware and are
evaluated in their own timezone.
"""

import calendar
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from math import ceil
from typing import Final

CONCURRENCY_RETRY_S: Final = 30


MB: Final = 1024 * 1024


@dataclass(frozen=True, slots=True)
class Plan:
    name: str
    monthly_render_seconds: int
    max_concurrent_jobs: int
    max_video_seconds: int
    # Uploaded source videos (POST /v1/uploads): file size and source length caps, and the total bytes a
    # tenant's unfinished and ready uploads may hold at once.
    max_upload_bytes: int = 250 * MB
    max_upload_seconds: int = 120
    max_upload_storage_bytes: int = 1024 * MB


PLANS: dict[str, Plan] = {
    "free": Plan("free", 300, 1, 60, 250 * MB, 120, 1024 * MB),
    "pro": Plan("pro", 6000, 3, 180, 1024 * MB, 300, 10240 * MB),
    "business": Plan("business", 60000, 10, 600, 3072 * MB, 1800, 30720 * MB),
}
# Uploads are deleted when unfinished this long after creation, or ready this long after their check with no
# queued or running job using them (the worker sweeps every tenant; creating an upload sweeps the caller's).
PENDING_UPLOAD_TTL: Final = timedelta(hours=24)
READY_UPLOAD_TTL: Final = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class Usage:
    period_start: date
    render_seconds_used: int = 0
    jobs_running: int = 0


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    reason: str | None = None
    retry_after_s: int | None = None


def _require_aware(now: datetime) -> None:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")


def _anchored_day(year: int, month: int, anchor_day: int) -> int:
    return min(anchor_day, calendar.monthrange(year, month)[1])


def billing_period_start(now: datetime, anchor_day: int) -> date:
    """First day of the monthly billing period that contains `now`.

    `anchor_day` must be in 1..31; in months with fewer days it clamps to the
    month's last day.
    """
    _require_aware(now)
    if not 1 <= anchor_day <= 31:
        raise ValueError("anchor_day must be in 1..31")
    year, month = now.year, now.month
    effective = _anchored_day(year, month, anchor_day)
    if now.day >= effective:
        return date(year, month, effective)
    if month == 1:
        year, month = year - 1, 12
    else:
        month -= 1
    return date(year, month, _anchored_day(year, month, anchor_day))


def next_period_start(period_start: date, anchor_day: int | None = None) -> date:
    """First day of the billing period after the one starting at `period_start`.

    Pass `anchor_day` when it can exceed the period's start day (e.g. anchor 31, period starting Feb 28).
    """
    year, month = divmod(period_start.year * 12 + period_start.month, 12)
    month += 1
    return date(year, month, _anchored_day(year, month, anchor_day or period_start.day))


def check_admission(plan: Plan, usage: Usage, now: datetime, anchor_day: int | None = None) -> Decision:
    """Decide whether one more job may start under `plan`.

    Concurrency is checked before the monthly render-seconds budget. Denials
    carry a short user-facing reason and a retry hint: a fixed 30 s hint for
    concurrency, the seconds until the next period for an exhausted budget.
    """
    _require_aware(now)
    if usage.jobs_running >= plan.max_concurrent_jobs:
        return Decision(allowed=False, reason="concurrency limit reached", retry_after_s=CONCURRENCY_RETRY_S)
    if usage.render_seconds_used >= plan.monthly_render_seconds:
        reset = datetime.combine(next_period_start(usage.period_start, anchor_day), time.min, tzinfo=now.tzinfo)
        wait = ceil((reset - now).total_seconds())
        return Decision(allowed=False, reason="monthly render quota exceeded", retry_after_s=max(wait, 0))
    return Decision(allowed=True)


def charge(usage: Usage, video_ms: int) -> Usage:
    """Return a new Usage with `video_ms` of rendered time added.

    Milliseconds round up to whole seconds; negative inputs count as zero so a
    charge never reduces usage.
    """
    seconds = (max(video_ms, 0) + 999) // 1000
    return replace(usage, render_seconds_used=max(usage.render_seconds_used, 0) + seconds)


def check_upload(plan: Plan, size_bytes: int) -> Decision:
    """Whether a new upload of `size_bytes` fits the plan's per-file cap."""
    if size_bytes <= 0:
        return Decision(allowed=False, reason="file is empty")
    if size_bytes > plan.max_upload_bytes:
        return Decision(
            allowed=False, reason=f"file is larger than this plan's {plan.max_upload_bytes // MB} MB upload limit"
        )
    return Decision(allowed=True)


def check_upload_storage(plan: Plan, held_bytes: int, size_bytes: int) -> Decision:
    """Whether a new upload of `size_bytes` fits next to the `held_bytes` the tenant's uploads already hold."""
    if held_bytes + size_bytes > plan.max_upload_storage_bytes:
        return Decision(
            allowed=False,
            reason=f"your uploads already use {held_bytes // MB} MB of this plan's "
            f"{plan.max_upload_storage_bytes // MB} MB upload storage; delete uploads you no longer need",
        )
    return Decision(allowed=True)


def clamp_target_duration(plan: Plan, requested_s: int) -> int:
    """Clamp a requested video duration to [1, plan.max_video_seconds] seconds."""
    return max(1, min(requested_s, plan.max_video_seconds))


def check_llm_calls(
    limit: int, used: int, period_start: date, now: datetime, anchor_day: int | None = None
) -> Decision:
    """Whether one more paid LLM call (POST /v1/scripts, POST /v1/research) fits the plan's monthly call budget.

    `used` counts every call attempted in the billing period that starts at `period_start`, failed ones included.
    A denial carries the seconds until the next billing period starts.
    """
    _require_aware(now)
    if used < limit:
        return Decision(allowed=True)
    reset = datetime.combine(next_period_start(period_start, anchor_day), time.min, tzinfo=now.tzinfo)
    wait = ceil((reset - now).total_seconds())
    return Decision(
        allowed=False,
        reason=f"this plan's monthly budget of {limit} script and research calls is used up",
        retry_after_s=max(wait, 1),
    )


def effective_concurrent_limit(
    plan: Plan,
    *,
    host_worker_slots: int | None = None,
    active_tenants: int = 1,
    burst_multiplier: int = 2,
) -> int:
    """Bound `plan.max_concurrent_jobs` to host worker capacity and multi-tenant fair share.

    When `host_worker_slots` is `None`, returns `plan.max_concurrent_jobs` unchanged.
    Otherwise caps in-flight jobs to `min(plan.max_concurrent_jobs, max(1, ceil(host_envelope / active_tenants)))`
    where `host_envelope = host_worker_slots * burst_multiplier`.
    """
    if host_worker_slots is not None and host_worker_slots < 1:
        raise ValueError("host_worker_slots must be >= 1 or None")
    if active_tenants < 1:
        raise ValueError("active_tenants must be >= 1")
    if burst_multiplier < 1:
        raise ValueError("burst_multiplier must be >= 1")
    if host_worker_slots is None:
        return plan.max_concurrent_jobs
    host_envelope = host_worker_slots * burst_multiplier
    fair_cap = max(1, ceil(host_envelope / active_tenants))
    return min(plan.max_concurrent_jobs, fair_cap)


def check_fair_admission(
    plan: Plan,
    usage: Usage,
    now: datetime,
    *,
    anchor_day: int | None = None,
    host_worker_slots: int | None = None,
    active_tenants: int = 1,
    burst_multiplier: int = 2,
    host_active_jobs: int = 0,
    max_host_active_jobs: int | None = None,
) -> Decision:
    """Decide admission under global host queue capacity, plan quotas, and per-tenant fair share."""
    _require_aware(now)
    if host_active_jobs < 0:
        raise ValueError("host_active_jobs must be >= 0")
    if max_host_active_jobs is not None and max_host_active_jobs < 1:
        raise ValueError("max_host_active_jobs must be >= 1 or None")
    effective_limit = effective_concurrent_limit(
        plan,
        host_worker_slots=host_worker_slots,
        active_tenants=active_tenants,
        burst_multiplier=burst_multiplier,
    )
    if max_host_active_jobs is not None and host_active_jobs >= max_host_active_jobs:
        return Decision(allowed=False, reason="server queue at capacity", retry_after_s=CONCURRENCY_RETRY_S)
    base = check_admission(plan, usage, now, anchor_day=anchor_day)
    if not base.allowed:
        return base
    if usage.jobs_running >= effective_limit:
        return Decision(
            allowed=False,
            reason="fair-share concurrency limit reached",
            retry_after_s=CONCURRENCY_RETRY_S,
        )
    return Decision(allowed=True)


def _validate_fair_dispatch_inputs(
    running_by_tenant: Mapping[str, int] | None,
    plan_limits: Mapping[str, int] | None,
    host_worker_slots: int | None,
    last_served_tenants: Sequence[str],
) -> None:
    if host_worker_slots is not None and host_worker_slots < 1:
        raise ValueError("host_worker_slots must be >= 1 or None")
    if isinstance(last_served_tenants, (str, bytes)):
        raise ValueError("last_served_tenants must be a sequence of tenant IDs, not a string")
    if running_by_tenant is not None and any(count < 0 for count in running_by_tenant.values()):
        raise ValueError("running_by_tenant counts must be >= 0")
    if plan_limits is not None and any(limit < 1 for limit in plan_limits.values()):
        raise ValueError("plan_limits values must be >= 1")


def select_next_tenant_fair[T](
    queued_by_tenant: Mapping[str, Sequence[T]],
    *,
    running_by_tenant: Mapping[str, int] | None = None,
    plan_limits: Mapping[str, int] | None = None,
    host_worker_slots: int | None = None,
    last_served_tenants: Sequence[str] = (),
) -> tuple[str, T] | None:
    """Deterministic Least-Active-First + Least-Recently-Served Round-Robin tenant selector."""
    _validate_fair_dispatch_inputs(running_by_tenant, plan_limits, host_worker_slots, last_served_tenants)
    running = running_by_tenant or {}
    limits = plan_limits or {}

    if host_worker_slots is not None and sum(running.values()) >= host_worker_slots:
        return None

    eligible = [
        tenant
        for tenant, items in queued_by_tenant.items()
        if len(items) > 0 and (tenant not in limits or running.get(tenant, 0) < limits[tenant])
    ]
    if not eligible:
        return None

    last_pos = {tenant: idx for idx, tenant in enumerate(last_served_tenants)}

    def _rank_key(tenant: str) -> tuple[int, int, int, str]:
        run_count = running.get(tenant, 0)
        if tenant not in last_pos:
            return (run_count, 0, -1, str(tenant))
        return (run_count, 1, last_pos[tenant], str(tenant))

    winner = min(eligible, key=_rank_key)
    return winner, queued_by_tenant[winner][0]


def schedule_fair_batch[T](
    queued_by_tenant: Mapping[str, Sequence[T]],
    *,
    running_by_tenant: Mapping[str, int] | None = None,
    plan_limits: Mapping[str, int] | None = None,
    host_worker_slots: int | None = None,
    last_served_tenants: Sequence[str] = (),
    max_dispatch: int | None = None,
) -> list[tuple[str, T]]:
    """Simulate multi-step fair dispatch across tenants without mutating caller inputs."""
    _validate_fair_dispatch_inputs(running_by_tenant, plan_limits, host_worker_slots, last_served_tenants)
    if max_dispatch is not None and max_dispatch < 0:
        raise ValueError("max_dispatch must be >= 0 or None")

    local_queues: dict[str, list[T]] = {tenant: list(items) for tenant, items in queued_by_tenant.items()}
    local_running: dict[str, int] = dict(running_by_tenant or {})
    local_history: list[str] = list(last_served_tenants)
    dispatched: list[tuple[str, T]] = []

    while max_dispatch is None or len(dispatched) < max_dispatch:
        picked = select_next_tenant_fair(
            local_queues,
            running_by_tenant=local_running,
            plan_limits=plan_limits,
            host_worker_slots=host_worker_slots,
            last_served_tenants=local_history,
        )
        if picked is None:
            break
        winner, item = picked
        local_queues[winner].pop(0)
        local_running[winner] = local_running.get(winner, 0) + 1
        local_history.append(winner)
        dispatched.append((winner, item))

    return dispatched
