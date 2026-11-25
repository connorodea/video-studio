"""Usage for quota checks, derived from native jobs and pending clip workflows (no counters to drift)."""

import uuid
from datetime import datetime

from sqlalchemy import and_, literal, null, or_, select
from sqlalchemy.orm import Session

from video_studio.db import ClipWorkflow, Job, JobStatus, Tenant
from video_studio.quotas import (
    PLANS,
    Decision,
    Plan,
    Usage,
    billing_period_start,
    charge,
    check_admission,
    clip_render_seconds,
)


def plan_for(tenant: Tenant) -> Plan:
    return PLANS.get(tenant.plan, PLANS["free"])


def current_usage(
    db: Session, tenant: Tenant, now: datetime, *, transfer_workflow_id: uuid.UUID | None = None
) -> Usage:
    """Count a workflow reservation until its native clip job owns it.

    The optional exclusion is internal to an atomic handoff under the tenant lock;
    the caller must admit the replacement native job in the same transaction.
    """
    anchor = tenant.created_at.day
    start = billing_period_start(now, anchor)
    period_start_dt = datetime.combine(start, datetime.min.time(), tzinfo=now.tzinfo)
    # One snapshot at READ COMMITTED: a workflow-to-job handoff or job completion
    # must never be omitted or counted twice by separate reads.
    active = (JobStatus.QUEUED, JobStatus.RUNNING)
    jobs = select(literal(False), Job.status, Job.kind, Job.options, Job.result).where(
        Job.tenant_id == tenant.id,
        or_(Job.status.in_(active), and_(Job.status == JobStatus.SUCCEEDED, Job.finished_at >= period_start_dt)),
    )
    pending = select(literal(True), null(), null(), ClipWorkflow.options, null()).where(
        ClipWorkflow.tenant_id == tenant.id,
        ClipWorkflow.state.in_(("transcribing", "waiting")),
        ClipWorkflow.clips_job_id.is_(None),
    )
    if transfer_workflow_id is not None:
        pending = pending.where(ClipWorkflow.id != transfer_workflow_id)
    rows = db.execute(jobs.union_all(pending))
    used = Usage(period_start=start)
    running = reserved = clip_jobs = 0
    for is_workflow, state, kind, options, result in rows:
        if is_workflow:
            reserved += clip_render_seconds(options)
        elif state == JobStatus.SUCCEEDED:
            used = charge(used, int((result or {}).get("duration_ms", 0)))
        else:
            running += 1
            if kind == "studio_clips":
                clip_jobs += 1
                reserved += clip_render_seconds(options)
    return Usage(
        period_start=start,
        render_seconds_used=used.render_seconds_used,
        jobs_running=running,
        render_seconds_reserved=reserved,
        clip_jobs_running=clip_jobs,
    )


def admit(
    db: Session,
    tenant_id: uuid.UUID,
    now: datetime,
    *,
    requested_render_seconds: int = 0,
    transfer_workflow_id: uuid.UUID | None = None,
) -> Decision:
    """Lock the tenant row so concurrent requests are admitted one at a time, then decide."""
    tenant = db.execute(
        select(Tenant).where(Tenant.id == tenant_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one()
    return check_admission(
        plan_for(tenant),
        current_usage(db, tenant, now, transfer_workflow_id=transfer_workflow_id),
        now,
        anchor_day=tenant.created_at.day,
        requested_render_seconds=requested_render_seconds,
    )


# Bulk creation (batches, experiments) queues many jobs at once, so it is checked against what the jobs would
# cost, not only against what has been used: a queue-depth cap per plan, and projected render seconds using a
# typical video length.
QUEUE_DEPTH_PER_SLOT = 10
ESTIMATED_VIDEO_SECONDS = 60


def bulk_rejection(plan, usage, new_jobs: int) -> str | None:
    """Reason to refuse queueing `new_jobs` more jobs, or None when they fit the plan."""
    pending = usage.jobs_running + new_jobs
    if pending > plan.max_concurrent_jobs * QUEUE_DEPTH_PER_SLOT:
        return (
            f"too many queued jobs: {pending} would exceed this plan's limit of "
            f"{plan.max_concurrent_jobs * QUEUE_DEPTH_PER_SLOT}"
        )
    estimate = min(plan.max_video_seconds, ESTIMATED_VIDEO_SECONDS)
    # Native clip bundles reserve their full requested bound, rather than the ordinary
    # single-video estimate. Do not count the same clip jobs twice.
    estimated = (pending - usage.clip_jobs_running) * estimate
    if usage.render_seconds_used + usage.render_seconds_reserved + estimated > plan.monthly_render_seconds:
        return "these jobs would exceed the monthly render quota"
    return None
