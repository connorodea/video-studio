"""Capacity waits are not render failures (reconciled from PR #239)."""

import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import update

from video_studio import jobs, worker
from video_studio.db import Job, JobStatus, session_scope, utcnow


class DeferredRetry(Exception):
    pass


def _delivery(total_retries, failure_retries=None):
    calls = []

    def retry(**kwargs):
        calls.append(kwargs)
        return DeferredRetry()

    task = SimpleNamespace(
        request=SimpleNamespace(retries=total_retries),
        max_retries=worker.generate.max_retries,
        retry=retry,
    )
    # Invoke the real bound Celery task implementation, without contacting a broker.
    args = () if failure_retries is None else (failure_retries,)
    return task, calls, args


def test_capacity_waits_preserve_full_failure_budget(monkeypatch):
    job_id = uuid.uuid4()
    monkeypatch.setattr(worker, "get_settings", lambda: SimpleNamespace(max_retries=2))
    final_flags = []
    outcomes = [jobs.JobDeferred()] * 5 + [jobs.RetryableJobError()] * 2 + [JobStatus.SUCCEEDED]

    def execute(jid, _settings, _providers, *, final_attempt):
        assert jid == job_id
        final_flags.append(final_attempt)
        outcome = outcomes[len(final_flags) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(worker, "execute", execute)
    failures = None
    countdowns = []
    for total in range(7):
        task, calls, args = _delivery(total, failures)
        with pytest.raises(DeferredRetry):
            worker.generate.run.__func__(task, str(job_id), *args)
        assert len(calls) == 1
        call = calls[0]
        assert call["args"] == (str(job_id),)
        failures = call["kwargs"]["failure_retries"]
        assert failures == max(0, total - 4)
        countdowns.append(call["countdown"])
    task, calls, args = _delivery(7, failures)
    assert worker.generate.run.__func__(task, str(job_id), *args) == JobStatus.SUCCEEDED.value
    assert calls == []
    assert final_flags == [False] * 7 + [True]
    assert countdowns == [20] * 5 + [15, 30]


@pytest.mark.parametrize("failure_retries", [0, 1, 2])
def test_real_failure_budget_is_independent_of_delivery_count(monkeypatch, failure_retries):
    monkeypatch.setattr(worker, "get_settings", lambda: SimpleNamespace(max_retries=2))
    flags = []

    def execute(*_args, final_attempt):
        flags.append(final_attempt)
        if final_attempt:
            return JobStatus.FAILED
        raise jobs.RetryableJobError("provider unavailable")

    monkeypatch.setattr(worker, "execute", execute)
    task, calls, args = _delivery(100, failure_retries)
    job_id = str(uuid.uuid4())
    if failure_retries == 2:
        assert worker.generate.run.__func__(task, job_id, *args) == "failed"
        assert calls == []
    else:
        with pytest.raises(DeferredRetry):
            worker.generate.run.__func__(task, job_id, *args)
        assert calls[0]["kwargs"] == {"failure_retries": failure_retries + 1}
        assert calls[0]["countdown"] == 15 * 2**failure_retries
    assert flags == [failure_retries == 2]


def test_legacy_message_retains_retry_count(monkeypatch):
    monkeypatch.setattr(worker, "get_settings", lambda: SimpleNamespace(max_retries=4))

    def execute(*_args, final_attempt):
        assert not final_attempt
        raise jobs.JobDeferred()

    monkeypatch.setattr(worker, "execute", execute)
    task, calls, args = _delivery(2)
    with pytest.raises(DeferredRetry):
        worker.generate.run.__func__(task, str(uuid.uuid4()), *args)
    assert calls[0]["kwargs"] == {"failure_retries": 2}
    assert calls[0]["countdown"] == 20


def test_retry_backoff_remains_bounded(monkeypatch):
    monkeypatch.setattr(worker, "get_settings", lambda: SimpleNamespace(max_retries=10000))

    def execute(*_args, final_attempt):
        assert not final_attempt
        raise jobs.RetryableJobError()

    monkeypatch.setattr(worker, "execute", execute)
    task, calls, args = _delivery(9999, 9999)
    with pytest.raises(DeferredRetry):
        worker.generate.run.__func__(task, str(uuid.uuid4()), *args)
    assert calls[0]["countdown"] == 300
    assert calls[0]["kwargs"] == {"failure_retries": 10000}


def test_capacity_task_has_no_celery_delivery_retry_cap():
    assert worker.generate.max_retries is None


@pytest.mark.db
@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.SUCCEEDED])
def test_deferred_heartbeat_cannot_touch_a_claimed_or_terminal_job(make_tenant, monkeypatch, status):
    tenant_id, _ = make_tenant("deferred-heartbeat", plan="business")
    old = utcnow() - timedelta(seconds=42)
    with session_scope() as db:
        job = Job(tenant_id=uuid.UUID(tenant_id), topic="capacity", status=JobStatus.QUEUED, heartbeat_at=old)
        db.add(job)
        db.flush()
        job_id = job.id

    def race_claim(jid):
        assert jid == job_id
        with session_scope() as db:
            db.execute(update(Job).where(Job.id == jid).values(status=status))
        raise jobs.JobDeferred()

    monkeypatch.setattr(jobs, "_claim", race_claim)
    with pytest.raises(jobs.JobDeferred):
        jobs.claim(job_id)
    with session_scope() as db:
        row = db.get(Job, job_id)
        assert row.status == status
        if status == JobStatus.QUEUED:
            assert row.heartbeat_at > old
        else:
            assert row.heartbeat_at == old


def test_eager_celery_replays_capacity_waits_without_spending_failures(monkeypatch):
    """Exercise Celery's actual retry-signature behavior in the locked runtime."""
    monkeypatch.setattr(worker, "get_settings", lambda: SimpleNamespace(max_retries=2))
    monkeypatch.setitem(worker.celery_app.conf, "task_eager_propagates", False)
    job_id = uuid.uuid4()
    final_flags = []
    outcomes = [jobs.JobDeferred()] * 5 + [jobs.RetryableJobError()] * 2 + [JobStatus.SUCCEEDED]

    def execute(jid, _settings, _providers, *, final_attempt):
        assert jid == job_id
        final_flags.append(final_attempt)
        outcome = outcomes[len(final_flags) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(worker, "execute", execute)
    result = worker.generate.apply(args=(str(job_id),))
    assert result.get() == JobStatus.SUCCEEDED.value
    assert final_flags == [False] * 7 + [True]
