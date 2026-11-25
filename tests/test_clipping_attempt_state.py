"""Attempt-state fencing and atomic Studio metering, reconciled from PR #239."""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from video_studio import jobs
from video_studio.db import Job, JobStatus, StudioUsage, session_scope, utcnow
from video_studio.studio import usage as meter

pytestmark = pytest.mark.db


def _job(make_tenant, status=JobStatus.RUNNING, *, cancelled=False):
    tid, _ = make_tenant("attempt-state", plan="business")
    with session_scope() as db:
        row = Job(
            tenant_id=uuid.UUID(tid),
            topic="attempt fencing",
            kind="studio_clips",
            status=status,
            attempts=2,
            cancel_requested=cancelled,
            progress=0.5,
            stage="render",
        )
        db.add(row)
        db.flush()
        return row.id


def _result(seconds):
    return {"duration_ms": seconds * 1000, "charged": [meter.charge("media_minutes", seconds / 60)]}


@pytest.mark.parametrize("status", list(JobStatus))
def test_stale_attempt_cannot_overwrite_state_or_meter(make_tenant, status):
    jid = _job(make_tenant, status)
    assert jobs._attempt_cancelled(jid, 1)
    assert not jobs._set_for_attempt(jid, 1, heartbeat_at=utcnow(), progress=0.9, stage="old")
    assert not jobs._set_for_attempt(jid, 1, status=JobStatus.QUEUED, error="old retry")
    assert not jobs._set_for_attempt(jid, 1, status=JobStatus.CANCELLED, finished_at=utcnow())
    assert not jobs._set_for_attempt(jid, 1, status=JobStatus.FAILED, error="old failure")
    assert jobs._settle_success(jid, 1, _result(60)) == status
    with session_scope() as db:
        row = db.get(Job, jid)
        assert row.status == status and row.attempts == 2
        assert row.progress == 0.5 and row.stage == "render"
        assert row.heartbeat_at is None and row.finished_at is None
        assert row.result is None and row.error is None
        assert db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all() == []


def test_winning_attempt_settles_once(make_tenant):
    jid = _job(make_tenant)
    assert not jobs._attempt_cancelled(jid, 2)
    assert jobs._set_for_attempt(jid, 2, progress=0.8, heartbeat_at=utcnow())
    winner = _result(12)
    assert jobs._settle_success(jid, 2, winner) == JobStatus.SUCCEEDED
    assert jobs._settle_success(jid, 2, _result(60)) == JobStatus.SUCCEEDED
    assert jobs._settle_success(jid, 1, _result(60)) == JobStatus.SUCCEEDED
    assert jobs._attempt_cancelled(jid, 2)
    assert not jobs._set_for_attempt(jid, 2, status=JobStatus.FAILED)
    with session_scope() as db:
        row = db.get(Job, jid)
        assert row.result == winner and row.progress == 1.0 and row.finished_at is not None
        charges = db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all()
        assert len(charges) == 1 and charges[0].quantity == pytest.approx(0.2)


def test_cancel_before_settlement_does_not_charge(make_tenant):
    jid = _job(make_tenant, cancelled=True)
    assert jobs._attempt_cancelled(jid, 2)
    assert jobs._settle_success(jid, 2, _result(12)) == JobStatus.CANCELLED
    with session_scope() as db:
        row = db.get(Job, jid)
        assert row.status == JobStatus.CANCELLED and row.result is None
        assert db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all() == []


def test_meter_failure_rolls_back_result_and_charge(make_tenant, monkeypatch):
    jid = _job(make_tenant)
    record = meter.record

    def fail_after_insert(*args):
        record(*args)
        args[0].flush()
        raise RuntimeError("settlement interrupted")

    monkeypatch.setattr(meter, "record", fail_after_insert)
    with pytest.raises(RuntimeError, match="settlement interrupted"):
        jobs._settle_success(jid, 2, _result(12))
    with session_scope() as db:
        row = db.get(Job, jid)
        assert row.status == JobStatus.RUNNING and row.result is None and row.finished_at is None
        assert db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all() == []
    monkeypatch.setattr(meter, "record", record)
    assert jobs._settle_success(jid, 2, _result(12)) == JobStatus.SUCCEEDED


def test_missing_job_is_not_an_active_attempt(database):
    jid = uuid.uuid4()
    assert jobs._attempt_cancelled(jid, 1)
    assert not jobs._set_for_attempt(jid, 1, progress=1.0)
    assert jobs._settle_success(jid, 1, _result(12)) == JobStatus.FAILED


@pytest.mark.parametrize("failure", [None, "cancel", "retry", "render", "unexpected"])
def test_superseded_worker_cannot_settle_or_retry(make_tenant, monkeypatch, tmp_path, failure):
    jid = _job(make_tenant)
    with session_scope() as db:
        claimed = db.get(Job, jid)
        db.expunge(claimed)
    monkeypatch.setattr(jobs, "claim", lambda _jid: claimed)

    def run_studio(_job, _settings, _directory, on_progress):
        with session_scope() as db:
            db.execute(update(Job).where(Job.id == jid).values(attempts=3, stage="replacement", progress=0.6))
        on_progress(0.95, "stale")
        errors = {
            "cancel": jobs.Cancelled("superseded"),
            "retry": OSError("retryable old failure"),
            "render": jobs.RenderError("permanent old failure"),
            "unexpected": RuntimeError("old crash"),
        }
        if failure is not None:
            raise errors[failure]
        return _result(60)

    monkeypatch.setattr(jobs, "_run_studio_job", run_studio)
    settings = SimpleNamespace(data_dir=tmp_path, storage_backend="local")
    assert jobs._execute(jid, settings, None, False) == JobStatus.RUNNING
    with session_scope() as db:
        row = db.get(Job, jid)
        assert row.status == JobStatus.RUNNING and row.attempts == 3
        assert row.stage == "replacement" and row.progress == 0.6
        assert row.result is None and row.error is None and row.finished_at is None
        assert db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all() == []


def test_studio_runner_returns_unsettled_charges(make_tenant, monkeypatch):
    from video_studio.studio import jobs as studio_jobs

    jid = _job(make_tenant)
    with session_scope() as db:
        claimed = db.get(Job, jid)
        db.expunge(claimed)
    charges = [meter.charge("media_minutes", 0.2)]
    monkeypatch.setitem(studio_jobs.RUNNERS, "studio_clips", lambda _ctx: {"duration_ms": 12000, "usage": charges})
    ctx = SimpleNamespace(job=claimed, on_progress=lambda *_args: None)
    summary = studio_jobs.run(ctx)
    assert summary == {"duration_ms": 12000, "charged": charges}
    with session_scope() as db:
        assert db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all() == []
    assert jobs._settle_success(jid, 2, summary) == JobStatus.SUCCEEDED
    with session_scope() as db:
        assert len(db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all()) == 1
