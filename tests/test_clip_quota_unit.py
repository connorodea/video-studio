"""Pure contract for the existing render-seconds entitlement and native clip reservations."""

from datetime import UTC, date, datetime

from video_studio.quotas import PLANS, Usage, check_admission, clip_render_seconds

NOW = datetime(2026, 11, 23, tzinfo=UTC)
START = date(2026, 11, 1)


def test_bundle_reservation_is_requested_count_times_maximum_not_a_flat_video():
    assert clip_render_seconds({"count": 10, "max_seconds": 60}) == 600
    assert clip_render_seconds({}) == 180
    assert clip_render_seconds({"count": 3, "max_seconds": "45"}) == 135
    assert clip_render_seconds({"count": -1, "max_seconds": 60}) == 0
    assert clip_render_seconds({"count": "invalid"}) == 0


def test_clips_may_exactly_fill_remaining_budget_but_not_exceed_it():
    usage = Usage(START, render_seconds_used=120)
    assert check_admission(PLANS["free"], usage, NOW, requested_render_seconds=180).allowed
    denied = check_admission(PLANS["free"], usage, NOW, requested_render_seconds=181)
    assert not denied.allowed and "request fewer or shorter clips" in denied.reason


def test_pending_reservation_reduces_available_budget_without_reporting_it_as_used():
    usage = Usage(START, render_seconds_used=100, jobs_running=1, render_seconds_reserved=5700, clip_jobs_running=1)
    assert check_admission(PLANS["pro"], usage, NOW, requested_render_seconds=200).allowed
    denied = check_admission(PLANS["pro"], usage, NOW, requested_render_seconds=201)
    assert not denied.allowed and denied.retry_after_s == 30
    assert "reserved" in denied.reason
    assert usage.render_seconds_used == 100


def test_ordinary_admission_cannot_ignore_a_fully_reserved_budget():
    usage = Usage(START, jobs_running=1, render_seconds_reserved=6000, clip_jobs_running=1)
    assert not check_admission(PLANS["pro"], usage, NOW).allowed
