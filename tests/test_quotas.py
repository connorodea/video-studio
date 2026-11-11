from dataclasses import FrozenInstanceError
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from video_studio.quotas import (
    MB,
    PLANS,
    Decision,
    Plan,
    Usage,
    billing_period_start,
    charge,
    check_admission,
    clamp_target_duration,
    next_period_start,
)

FREE = PLANS["free"]


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_plans_catalog():
    assert PLANS == {
        "free": Plan(
            "free", 300, 1, 60, max_upload_bytes=250 * MB, max_upload_seconds=120, max_upload_storage_bytes=1024 * MB
        ),
        "pro": Plan(
            "pro", 6000, 3, 180, max_upload_bytes=1024 * MB, max_upload_seconds=300, max_upload_storage_bytes=10240 * MB
        ),
        "business": Plan(
            "business",
            60000,
            10,
            600,
            max_upload_bytes=3072 * MB,
            max_upload_seconds=1800,
            max_upload_storage_bytes=30720 * MB,
        ),
    }


def test_period_start_on_anchor_day():
    assert billing_period_start(utc(2025, 6, 15), 15) == date(2025, 6, 15)


def test_period_start_before_anchor_rolls_to_previous_month():
    assert billing_period_start(utc(2025, 6, 14, 23, 59, 59), 15) == date(2025, 5, 15)


def test_january_rolls_to_december_of_previous_year():
    assert billing_period_start(utc(2025, 1, 5), 15) == date(2024, 12, 15)


def test_anchor_31_in_feb_non_leap():
    assert billing_period_start(utc(2025, 2, 27, 23, 59, 59), 31) == date(2025, 1, 31)
    assert billing_period_start(utc(2025, 2, 28), 31) == date(2025, 2, 28)
    assert billing_period_start(utc(2025, 3, 1), 31) == date(2025, 2, 28)
    assert billing_period_start(utc(2025, 3, 30, 23, 59, 59), 31) == date(2025, 2, 28)
    assert billing_period_start(utc(2025, 3, 31), 31) == date(2025, 3, 31)


def test_anchor_31_in_feb_leap_year():
    assert billing_period_start(utc(2024, 2, 28, 23, 59, 59), 31) == date(2024, 1, 31)
    assert billing_period_start(utc(2024, 2, 29), 31) == date(2024, 2, 29)
    assert billing_period_start(utc(2024, 3, 1), 31) == date(2024, 2, 29)


def test_anchor_30_clamps_to_28_in_feb():
    assert billing_period_start(utc(2025, 2, 27), 30) == date(2025, 1, 30)
    assert billing_period_start(utc(2025, 2, 28), 30) == date(2025, 2, 28)


def test_period_is_evaluated_in_now_own_timezone():
    local = datetime(2025, 2, 28, 1, 0, tzinfo=timezone(timedelta(hours=2)))
    assert local.astimezone(UTC).date() == date(2025, 2, 27)
    assert billing_period_start(local, 31) == date(2025, 2, 28)


def test_naive_now_rejected():
    with pytest.raises(ValueError):
        billing_period_start(datetime(2025, 2, 10), 31)


@pytest.mark.parametrize("anchor_day", [0, 32, -1])
def test_anchor_day_out_of_range_rejected(anchor_day):
    with pytest.raises(ValueError):
        billing_period_start(utc(2025, 2, 10), anchor_day)


def test_next_period_start_adds_one_month_with_clamping():
    assert next_period_start(date(2025, 1, 31)) == date(2025, 2, 28)
    assert next_period_start(date(2024, 1, 31)) == date(2024, 2, 29)
    assert next_period_start(date(2025, 2, 28)) == date(2025, 3, 28)
    assert next_period_start(date(2024, 12, 31)) == date(2025, 1, 31)
    assert next_period_start(date(2025, 6, 1)) == date(2025, 7, 1)


def test_admission_allowed_within_limits():
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=299, jobs_running=0)
    assert check_admission(FREE, usage, utc(2025, 2, 15, 12)) == Decision(allowed=True)


@pytest.mark.parametrize(
    "plan_name, render_seconds_used, jobs_running",
    [("free", 299, 0), ("pro", 5999, 2), ("business", 59999, 9)],
)
def test_admission_allowed_one_below_each_limit(plan_name, render_seconds_used, jobs_running):
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=render_seconds_used, jobs_running=jobs_running)
    assert check_admission(PLANS[plan_name], usage, utc(2025, 2, 15)).allowed is True


@pytest.mark.parametrize(
    "plan_name, render_seconds_used, jobs_running",
    [("free", 300, 1), ("pro", 6000, 3), ("business", 60000, 10)],
)
def test_admission_denied_at_exact_limits(plan_name, render_seconds_used, jobs_running):
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=render_seconds_used, jobs_running=jobs_running)
    decision = check_admission(PLANS[plan_name], usage, utc(2025, 2, 15))
    assert decision == Decision(allowed=False, reason="concurrency limit reached", retry_after_s=30)


def test_admission_denies_concurrency_with_fixed_retry_after():
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=0, jobs_running=1)
    decision = check_admission(FREE, usage, utc(2025, 2, 15, 12))
    assert decision.allowed is False
    assert decision.reason == "concurrency limit reached"
    assert decision.retry_after_s == 30


def test_concurrency_is_checked_before_the_monthly_quota():
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=300, jobs_running=1)
    decision = check_admission(FREE, usage, utc(2025, 2, 15, 12))
    assert decision.reason == "concurrency limit reached"
    assert decision.retry_after_s == 30


def test_admission_denies_exhausted_monthly_quota_with_exact_retry_after():
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=300, jobs_running=0)
    decision = check_admission(FREE, usage, utc(2025, 2, 15, 12))
    assert decision.allowed is False
    assert decision.reason == "monthly render quota exceeded"
    # 12.5 days from 2025-02-15T12:00Z to the next period start, 2025-02-28T00:00Z.
    assert decision.retry_after_s == 1_080_000


def test_admission_quota_retry_after_in_leap_year():
    usage = Usage(period_start=date(2024, 1, 31), render_seconds_used=300)
    decision = check_admission(FREE, usage, utc(2024, 2, 15))
    assert decision.allowed is False
    # 14 days from 2024-02-15T00:00Z to 2024-02-29T00:00Z.
    assert decision.retry_after_s == 1_209_600


def test_admission_quota_retry_rounds_partial_seconds_up():
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=300)
    decision = check_admission(FREE, usage, utc(2025, 2, 27, 23, 59, 59, 500_000))
    assert decision.retry_after_s == 1


def test_admission_quota_retry_is_zero_when_usage_period_is_stale():
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=300)
    decision = check_admission(FREE, usage, utc(2025, 6, 1))
    assert decision.allowed is False
    assert decision.retry_after_s == 0


def test_admission_rejects_naive_now():
    usage = Usage(period_start=date(2025, 1, 31))
    with pytest.raises(ValueError):
        check_admission(FREE, usage, datetime(2025, 2, 15))


def test_charging_until_the_limit_blocks_admission():
    usage = Usage(period_start=date(2025, 1, 31))
    for _ in range(5):
        usage = charge(usage, 60_000)
    assert usage.render_seconds_used == 300
    decision = check_admission(FREE, usage, utc(2025, 2, 15, 12))
    assert decision.reason == "monthly render quota exceeded"


def test_charge_rounds_1_ms_up_to_a_full_second():
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=10)
    assert charge(usage, 1).render_seconds_used == 11


def test_charge_counts_exactly_1000_ms_as_one_second():
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=10)
    assert charge(usage, 1000).render_seconds_used == 11


def test_charge_rounds_1001_ms_up_to_two_seconds():
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=10)
    assert charge(usage, 1001).render_seconds_used == 12


def test_charge_of_zero_ms_leaves_usage_unchanged():
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=10)
    assert charge(usage, 0) == usage


def test_charge_never_reduces_usage():
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=10)
    assert charge(usage, -5_000).render_seconds_used == 10


def test_charge_returns_new_usage_and_keeps_other_fields():
    usage = Usage(period_start=date(2025, 1, 31), render_seconds_used=10, jobs_running=2)
    charged = charge(usage, 2_500)
    assert charged is not usage
    assert charged == Usage(period_start=date(2025, 1, 31), render_seconds_used=13, jobs_running=2)
    assert usage.render_seconds_used == 10


def test_usage_is_immutable():
    usage = Usage(period_start=date(2025, 1, 31))
    with pytest.raises(FrozenInstanceError):
        usage.render_seconds_used = 5


def test_clamp_target_duration_within_plan_is_unchanged():
    assert clamp_target_duration(FREE, 60) == 60
    assert clamp_target_duration(PLANS["pro"], 30) == 30


def test_clamp_target_duration_caps_at_plan_max():
    assert clamp_target_duration(FREE, 61) == 60
    assert clamp_target_duration(PLANS["business"], 3_600) == 600


def test_clamp_target_duration_floors_at_one_second():
    assert clamp_target_duration(FREE, 0) == 1
    assert clamp_target_duration(FREE, -10) == 1


def test_next_period_keeps_anchor_after_short_month():
    from video_studio.quotas import next_period_start

    assert next_period_start(date(2027, 2, 28), anchor_day=31) == date(2027, 3, 31)
    assert next_period_start(date(2027, 2, 28)) == date(2027, 3, 28)


def test_bulk_rejection_caps_queue_depth_and_projected_spend():
    from datetime import date

    from video_studio.quotas import PLANS, Usage
    from video_studio.usage import bulk_rejection

    free, business = PLANS["free"], PLANS["business"]
    fresh = Usage(period_start=date(2026, 10, 1))
    assert bulk_rejection(free, fresh, 5) is None  # 5 x 60 s = the 300 s month
    assert "monthly render quota" in bulk_rejection(free, fresh, 6)
    assert "queued jobs" in bulk_rejection(free, fresh, 11)
    busy = Usage(period_start=date(2026, 10, 1), jobs_running=99)
    assert bulk_rejection(business, busy, 1) is None
    assert "queued jobs" in bulk_rejection(business, busy, 2)
    spent = Usage(period_start=date(2026, 10, 1), render_seconds_used=59_950)
    assert "monthly render quota" in bulk_rejection(business, spent, 1)


def test_upload_storage_cap_counts_files_already_held():
    from video_studio.quotas import MB, check_upload_storage

    free = PLANS["free"]
    assert free.max_upload_storage_bytes >= free.max_upload_bytes
    assert PLANS["pro"].max_upload_storage_bytes > free.max_upload_storage_bytes
    assert check_upload_storage(free, 0, 100 * MB).allowed
    full = check_upload_storage(free, free.max_upload_storage_bytes - 10 * MB, 100 * MB)
    assert not full.allowed and "MB" in full.reason and "delete" in full.reason


# ---------------------------------------------------------------------------
# Host-capacity bounds & multi-tenant queue fairness (Lane A38)
# ---------------------------------------------------------------------------


def test_effective_concurrent_limit_caps_business_to_host_envelope_and_fair_share():
    import video_studio.quotas as quotas_mod

    free, pro, business = PLANS["free"], PLANS["pro"], PLANS["business"]

    # Unbounded (None) preserves raw plan limits.
    assert quotas_mod.effective_concurrent_limit(business, host_worker_slots=None) == 10
    assert quotas_mod.effective_concurrent_limit(pro, host_worker_slots=None) == 3
    assert quotas_mod.effective_concurrent_limit(free, host_worker_slots=None) == 1

    # 2-slot host (burst_multiplier=2 -> envelope=4) bounds uncontended business (10) to 4.
    assert quotas_mod.effective_concurrent_limit(business, host_worker_slots=2, active_tenants=1) == 4
    assert quotas_mod.effective_concurrent_limit(pro, host_worker_slots=2, active_tenants=1) == 3
    assert quotas_mod.effective_concurrent_limit(free, host_worker_slots=2, active_tenants=1) == 1

    # Contention across 2, 3, 4, 8 active tenants scales fair share to 2, 2, 1, 1 without exceeding plan cap.
    assert quotas_mod.effective_concurrent_limit(business, host_worker_slots=2, active_tenants=2) == 2
    assert quotas_mod.effective_concurrent_limit(business, host_worker_slots=2, active_tenants=3) == 2
    assert quotas_mod.effective_concurrent_limit(business, host_worker_slots=2, active_tenants=4) == 1
    assert quotas_mod.effective_concurrent_limit(business, host_worker_slots=2, active_tenants=8) == 1
    assert quotas_mod.effective_concurrent_limit(free, host_worker_slots=8, active_tenants=1) == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"host_worker_slots": 0},
        {"host_worker_slots": -2},
        {"host_worker_slots": 2, "active_tenants": 0},
        {"host_worker_slots": 2, "burst_multiplier": 0},
    ],
)
def test_effective_concurrent_limit_rejects_invalid_parameters(kwargs):
    import video_studio.quotas as quotas_mod

    with pytest.raises(ValueError):
        quotas_mod.effective_concurrent_limit(PLANS["business"], **kwargs)


def test_check_fair_admission_enforces_host_cap_plan_quota_and_fair_share():
    import video_studio.quotas as quotas_mod

    business = PLANS["business"]
    now = utc(2025, 2, 15, 12)

    # 1. Global host backpressure takes top precedence.
    usage_ok = Usage(period_start=date(2025, 1, 31), render_seconds_used=0, jobs_running=0)
    at_cap = quotas_mod.check_fair_admission(
        business,
        usage_ok,
        now,
        host_worker_slots=2,
        host_active_jobs=8,
        max_host_active_jobs=8,
    )
    assert at_cap == Decision(allowed=False, reason="server queue at capacity", retry_after_s=30)

    # 2. Plan concurrency limit ("concurrency limit reached") preserved.
    at_plan = Usage(period_start=date(2025, 1, 31), render_seconds_used=0, jobs_running=10)
    assert quotas_mod.check_fair_admission(business, at_plan, now, host_worker_slots=8) == Decision(
        allowed=False,
        reason="concurrency limit reached",
        retry_after_s=30,
    )

    # 3. Monthly render quota ("monthly render quota exceeded" + exact reset) preserved.
    exhausted = Usage(period_start=date(2025, 1, 31), render_seconds_used=60_000, jobs_running=0)
    quota_denial = quotas_mod.check_fair_admission(business, exhausted, now, host_worker_slots=2)
    assert quota_denial == Decision(
        allowed=False,
        reason="monthly render quota exceeded",
        retry_after_s=1_080_000,
    )

    # 4. Fair-share cap denies business at 4 on a 2-slot host (uncontended) and at 2 under contention.
    four_running = Usage(period_start=date(2025, 1, 31), render_seconds_used=100, jobs_running=4)
    assert quotas_mod.check_fair_admission(business, four_running, now, host_worker_slots=2, active_tenants=1) == (
        Decision(allowed=False, reason="fair-share concurrency limit reached", retry_after_s=30)
    )
    three_running = Usage(period_start=date(2025, 1, 31), render_seconds_used=100, jobs_running=3)
    assert (
        quotas_mod.check_fair_admission(business, three_running, now, host_worker_slots=2, active_tenants=1).allowed
        is True
    )
    assert quotas_mod.check_fair_admission(business, three_running, now, host_worker_slots=2, active_tenants=2) == (
        Decision(allowed=False, reason="fair-share concurrency limit reached", retry_after_s=30)
    )

    # 5. Naive `now` and negative host_active_jobs rejected.
    with pytest.raises(ValueError):
        quotas_mod.check_fair_admission(business, usage_ok, datetime(2025, 2, 15))
    with pytest.raises(ValueError):
        quotas_mod.check_fair_admission(business, usage_ok, now, host_active_jobs=-1)


def test_select_next_tenant_fair_prevents_starvation_and_round_robins_ties():
    import video_studio.quotas as quotas_mod

    queued = {
        "t_business": [f"biz-{i}" for i in range(10)],
        "t_free": ["free-0"],
        "t_pro": ["pro-0"],
    }
    plan_limits = {"t_business": 10, "t_free": 1, "t_pro": 3}

    # Business already has 1 running; newly arrived free & pro have 0 running -> free & pro jump ahead!
    first = quotas_mod.select_next_tenant_fair(
        queued,
        running_by_tenant={"t_business": 1, "t_free": 0, "t_pro": 0},
        plan_limits=plan_limits,
        host_worker_slots=4,
    )
    assert first == ("t_free", "free-0")

    # Round-robin across tied 0-running tenants using both unique list and multi-step append log.
    assert quotas_mod.select_next_tenant_fair(
        {"t_a": ["a1"], "t_b": ["b1"], "t_c": ["c1"]},
        last_served_tenants=["t_a", "t_b"],
    ) == ("t_c", "c1")
    assert quotas_mod.select_next_tenant_fair(
        {"t_a": ["a2"], "t_b": ["b2"]},
        last_served_tenants=["t_a", "t_b", "t_a"],
    ) == ("t_b", "b2")

    # Returns None when host_worker_slots are full or all queued tenants hit plan_limits.
    assert (
        quotas_mod.select_next_tenant_fair(
            queued,
            running_by_tenant={"t_business": 2},
            host_worker_slots=2,
        )
        is None
    )
    assert (
        quotas_mod.select_next_tenant_fair(
            {"t_free": ["free-blocked"]},
            running_by_tenant={"t_free": 1},
            plan_limits={"t_free": 1},
        )
        is None
    )


def test_schedule_fair_batch_dispatches_idle_tenants_ahead_without_mutating_inputs():
    import video_studio.quotas as quotas_mod

    queued = {
        "t_business": [f"biz-{i}" for i in range(5)],
        "t_free": ["free-0"],
        "t_pro": ["pro-0", "pro-1", "pro-2"],
    }
    running = {"t_business": 1}
    limits = {"t_business": 10, "t_free": 1, "t_pro": 3}

    batch = quotas_mod.schedule_fair_batch(
        queued,
        running_by_tenant=running,
        plan_limits=limits,
        host_worker_slots=6,
    )
    # Idle t_free & t_pro jump ahead first; then least-active + round-robin alternates up to 6 slots.
    assert batch == [
        ("t_free", "free-0"),
        ("t_pro", "pro-0"),
        ("t_business", "biz-0"),
        ("t_pro", "pro-1"),
        ("t_business", "biz-1"),
    ]
    # Caller inputs remain untouched.
    assert len(queued["t_business"]) == 5
    assert len(queued["t_free"]) == 1
    assert len(queued["t_pro"]) == 3
    assert running == {"t_business": 1}


def test_usage_cluster_snapshot_fair_admit_and_bulk_rejection_sqlite_memory():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    import video_studio.usage as usage_mod
    from video_studio.db import Base, Batch, ChannelProfile, Job, JobStatus, Tenant, Upload

    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            Batch.__table__,
            Upload.__table__,
            ChannelProfile.__table__,
            Job.__table__,
        ],
    )
    now = utc(2026, 11, 11, 10, 0)
    created = utc(2026, 11, 1, 0, 0)

    with Session(engine) as db:
        biz = Tenant(name="Biz Corp", plan="business", created_at=created)
        pro = Tenant(name="Pro Studio", plan="pro", created_at=created)
        idle = Tenant(name="Idle Free", plan="free", created_at=created)
        db.add_all([biz, pro, idle])
        db.flush()

        # Biz has 2 RUNNING + 1 QUEUED + 1 SUCCEEDED; Pro has 1 RUNNING + 1 FAILED.
        db.add_all(
            [
                Job(tenant_id=biz.id, topic="b1", status=JobStatus.RUNNING, created_at=now),
                Job(tenant_id=biz.id, topic="b2", status=JobStatus.RUNNING, created_at=now),
                Job(tenant_id=biz.id, topic="b3", status=JobStatus.QUEUED, created_at=now),
                Job(
                    tenant_id=biz.id,
                    topic="b0",
                    status=JobStatus.SUCCEEDED,
                    result={"duration_ms": 15_000},
                    finished_at=now,
                    created_at=created,
                ),
                Job(tenant_id=pro.id, topic="p1", status=JobStatus.RUNNING, created_at=now),
                Job(tenant_id=pro.id, topic="p0", status=JobStatus.FAILED, finished_at=now, created_at=created),
            ]
        )
        db.commit()

        # Total active (QUEUED + RUNNING) = 4 across 2 active tenants (biz + pro).
        assert usage_mod.cluster_queue_snapshot(db) == (2, 4)
        assert usage_mod.cluster_queue_snapshot(db, exclude_tenant_id=biz.id) == (1, 4)
        assert usage_mod.cluster_queue_snapshot(db, exclude_tenant_id=idle.id) == (2, 4)

        # Backward compatibility: default `admit(db, biz.id, now)` ignores host_worker_slots and allows (3 < 10).
        assert usage_mod.admit(db, biz.id, now) == Decision(allowed=True)

        # Fair admission on a 2-slot host: 2 active tenants -> fair_cap = ceil(4 / 2) = 2; biz has 3 -> denied!
        assert usage_mod.admit(db, biz.id, now, host_worker_slots=2) == Decision(
            allowed=False,
            reason="fair-share concurrency limit reached",
            retry_after_s=30,
        )

        # Idle free tenant has 0 active jobs -> allowed under fair share, unless max_host_active_jobs=4 is saturated!
        assert usage_mod.admit(db, idle.id, now, host_worker_slots=2, max_host_active_jobs=8) == Decision(allowed=True)
        assert usage_mod.admit(db, idle.id, now, host_worker_slots=2, max_host_active_jobs=4) == Decision(
            allowed=False,
            reason="server queue at capacity",
            retry_after_s=30,
        )

        # Host-bounded bulk_rejection caps business queue depth to 4 * 10 = 40 on a 2-slot host.
        biz_usage = usage_mod.current_usage(db, biz, now)
        assert biz_usage.jobs_running == 3
        assert biz_usage.render_seconds_used == 15
        assert usage_mod.bulk_rejection(PLANS["business"], biz_usage, 38) is None  # default unbounded: 41 <= 100
        assert usage_mod.bulk_rejection(PLANS["business"], biz_usage, 37, host_worker_slots=2) is None  # 40 <= 40
        rejected_msg = usage_mod.bulk_rejection(PLANS["business"], biz_usage, 38, host_worker_slots=2)
        assert rejected_msg == "too many queued jobs: 41 would exceed this plan's limit of 40"
