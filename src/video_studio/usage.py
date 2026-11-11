"""Usage for quota checks, derived from the jobs table (one source of truth, no counters to drift)."""

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from video_studio.db import Job, JobStatus, Tenant
from video_studio.quotas import (
    PLANS,
    Decision,
    Plan,
    Usage,
    billing_period_start,
    charge,
    check_admission,
    check_fair_admission,
    effective_concurrent_limit,
)

_ACTIVE_JOB_STATUSES = (JobStatus.QUEUED, JobStatus.RUNNING)


def plan_for(tenant: Tenant) -> Plan:
    return PLANS.get(tenant.plan, PLANS["free"])


def current_usage(db: Session, tenant: Tenant, now: datetime) -> Usage:
    anchor = tenant.created_at.day
    start = billing_period_start(now, anchor)
    period_start_dt = datetime.combine(start, datetime.min.time(), tzinfo=now.tzinfo)
    running = (
        db.scalar(
            select(func.count())
            .select_from(Job)
            .where(Job.tenant_id == tenant.id, Job.status.in_(_ACTIVE_JOB_STATUSES))
        )
        or 0
    )
    usage = Usage(period_start=start, render_seconds_used=0, jobs_running=running)
    results = db.scalars(
        select(Job.result).where(
            Job.tenant_id == tenant.id, Job.status == JobStatus.SUCCEEDED, Job.finished_at >= period_start_dt
        )
    )
    for result in results:
        usage = charge(usage, int((result or {}).get("duration_ms", 0)))
    return usage


def cluster_queue_snapshot(db: Session, *, exclude_tenant_id: uuid.UUID | None = None) -> tuple[int, int]:
    """Return `(other_active_tenants, total_active_jobs)` across all `QUEUED` and `RUNNING` jobs."""
    total_active_jobs = (
        db.scalar(select(func.count()).select_from(Job).where(Job.status.in_(_ACTIVE_JOB_STATUSES))) or 0
    )
    other_filters = [Job.status.in_(_ACTIVE_JOB_STATUSES)]
    if exclude_tenant_id is not None:
        other_filters.append(Job.tenant_id != exclude_tenant_id)
    other_active_tenants = (
        db.scalar(select(func.count(func.distinct(Job.tenant_id))).select_from(Job).where(*other_filters)) or 0
    )
    return int(other_active_tenants), int(total_active_jobs)


def admit(
    db: Session,
    tenant_id: uuid.UUID,
    now: datetime,
    *,
    host_worker_slots: int | None = None,
    max_host_active_jobs: int | None = None,
    burst_multiplier: int = 2,
) -> Decision:
    """Lock the tenant row so concurrent requests are admitted one at a time, then decide."""
    tenant = db.execute(select(Tenant).where(Tenant.id == tenant_id).with_for_update()).scalar_one()
    plan = plan_for(tenant)
    usage = current_usage(db, tenant, now)
    if host_worker_slots is None and max_host_active_jobs is None:
        return check_admission(plan, usage, now, anchor_day=tenant.created_at.day)
    other_active_tenants, total_active_jobs = cluster_queue_snapshot(db, exclude_tenant_id=tenant_id)
    return check_fair_admission(
        plan,
        usage,
        now,
        anchor_day=tenant.created_at.day,
        host_worker_slots=host_worker_slots,
        active_tenants=other_active_tenants + 1,
        burst_multiplier=burst_multiplier,
        host_active_jobs=total_active_jobs,
        max_host_active_jobs=max_host_active_jobs,
    )


# Bulk creation (batches, experiments) queues many jobs at once, so it is checked against what the jobs would
# cost, not only against what has been used: a queue-depth cap per plan, and projected render seconds using a
# typical video length.
QUEUE_DEPTH_PER_SLOT = 10
ESTIMATED_VIDEO_SECONDS = 60


def bulk_rejection(
    plan: Plan,
    usage: Usage,
    new_jobs: int,
    *,
    host_worker_slots: int | None = None,
    active_tenants: int = 1,
    burst_multiplier: int = 2,
) -> str | None:
    """Reason to refuse queueing `new_jobs` more jobs, or None when they fit the plan."""
    slot_cap = effective_concurrent_limit(
        plan,
        host_worker_slots=host_worker_slots,
        active_tenants=active_tenants,
        burst_multiplier=burst_multiplier,
    )
    pending = usage.jobs_running + new_jobs
    if pending > slot_cap * QUEUE_DEPTH_PER_SLOT:
        return f"too many queued jobs: {pending} would exceed this plan's limit of {slot_cap * QUEUE_DEPTH_PER_SLOT}"
    estimate = min(plan.max_video_seconds, ESTIMATED_VIDEO_SECONDS)
    if usage.render_seconds_used + pending * estimate > plan.monthly_render_seconds:
        return "these jobs would exceed the monthly render quota"
    return None
