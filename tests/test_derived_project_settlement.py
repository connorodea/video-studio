"""Derived outputs are created only by the current successful worker attempt."""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from video_studio import jobs
from video_studio.db import Job, JobStatus, StudioProject, StudioUsage, session_scope, utcnow
from video_studio.studio import jobs as studio_jobs
from video_studio.studio import usage as meter

pytestmark = pytest.mark.db

KINDS = ("studio_cleanup", "studio_revoice", "studio_animate")
TRANSCRIPT = {"words": [{"text": "hello"}]}


def _setup(make_tenant, kind):
    tid, _ = make_tenant("derived-settlement", plan="business")
    with session_scope() as db:
        parent = StudioProject(tenant_id=uuid.UUID(tid), name="Recording", folder="/test", duration_ms=1000)
        db.add(parent)
        db.flush()
        job = Job(
            tenant_id=parent.tenant_id,
            topic="derived output",
            kind=kind,
            options={"project_id": str(parent.id)} if kind != "studio_animate" else {},
            status=JobStatus.RUNNING,
            attempts=2,
        )
        db.add(job)
        db.flush()
        return job.id, parent.id


def _result(jid, pid, name="Derived"):
    with session_scope() as db:
        job, parent = db.get(Job, jid), db.get(StudioProject, pid)
        result = {"kind": job.kind, "duration_ms": 1000, "charged": [meter.charge("renders", 1)]}
        if job.kind == "studio_animate":
            pending = {
                "name": name,
                "folder": "/",
                "kind": "animated",
                "duration_ms": 1000,
                "transcript": TRANSCRIPT,
                "edl": None,
                "spec": None,
                "tts_voice": None,
            }
        else:
            transcript = SimpleNamespace(to_json=lambda: TRANSCRIPT)
            pending = studio_jobs.derived_project_payload(parent, name, transcript, None, 1000)
            result["parent_project_id"] = str(pid)
        result["_derived_project_settlement"] = pending
        return result


def _assert_no_output(jid):
    with session_scope() as db:
        assert db.scalars(select(StudioProject).where(StudioProject.source_job_id == jid)).all() == []
        assert db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all() == []
        assert db.get(Job, jid).result is None


@pytest.mark.parametrize("kind", KINDS)
def test_success_creates_one_editable_project_and_charge(make_tenant, kind):
    jid, pid = _setup(make_tenant, kind)
    result = _result(jid, pid)
    _assert_no_output(jid)
    assert jobs._settle_success(jid, 2, result) == JobStatus.SUCCEEDED
    assert jobs._settle_success(jid, 2, result) == JobStatus.SUCCEEDED
    with session_scope() as db:
        child = db.scalars(select(StudioProject).where(StudioProject.source_job_id == jid)).one()
        job = db.get(Job, jid)
        assert child.tenant_id == job.tenant_id and child.duration_ms == 1000
        assert child.transcript == TRANSCRIPT
        assert child.folder == ("/" if kind == "studio_animate" else "/test")
        assert job.result["project_id"] == str(child.id)
        assert "_derived_project_settlement" not in job.result
        charge = db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).one()
        assert charge.project_id == child.id


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("change", ["stale", "cancelled", "storage_failed"])
def test_losing_attempt_creates_no_project_or_usage(make_tenant, kind, change):
    jid, pid = _setup(make_tenant, kind)
    result = _result(jid, pid)
    with session_scope() as db:
        job = db.get(Job, jid)
        if change == "stale":
            job.attempts = 3
        elif change == "cancelled":
            job.cancel_requested = True
        else:
            job.status = JobStatus.FAILED
    expected = {"stale": JobStatus.RUNNING, "cancelled": JobStatus.CANCELLED, "storage_failed": JobStatus.FAILED}
    assert jobs._settle_success(jid, 2, result) == expected[change]
    _assert_no_output(jid)


@pytest.mark.parametrize("change", ["edited", "deleted", "foreign", "wrong_parent", "missing"])
def test_parent_or_payload_conflict_fails_without_creating_child(make_tenant, change):
    jid, pid = _setup(make_tenant, "studio_cleanup")
    result = _result(jid, pid)
    foreign = None
    if change == "foreign":
        foreign, _ = make_tenant("foreign-derived", plan="business")
    with session_scope() as db:
        parent = db.get(StudioProject, pid)
        if change == "edited":
            parent.duration_ms = 2000
        elif change == "deleted":
            parent.deleted_at = utcnow()
        elif change == "foreign":
            parent.tenant_id = uuid.UUID(foreign)
        elif change == "wrong_parent":
            result["parent_project_id"] = str(uuid.uuid4())
        else:
            result.pop("_derived_project_settlement")
    assert jobs._settle_success(jid, 2, result) == JobStatus.FAILED
    _assert_no_output(jid)
    with session_scope() as db:
        assert db.get(Job, jid).error


def test_long_duplicate_name_stays_within_database_limit(make_tenant):
    jid, pid = _setup(make_tenant, "studio_cleanup")
    base = "x" * 200
    with session_scope() as db:
        db.get(StudioProject, pid).name = base
    result = _result(jid, pid, base)
    assert jobs._settle_success(jid, 2, result) == JobStatus.SUCCEEDED
    with session_scope() as db:
        child = db.scalars(select(StudioProject).where(StudioProject.source_job_id == jid)).one()
        assert child.name == "x" * 196 + " (2)"


def test_meter_failure_rolls_back_child_and_job_result(make_tenant, monkeypatch):
    jid, pid = _setup(make_tenant, "studio_animate")
    result = _result(jid, pid)
    record = meter.record

    def fail_after_insert(*args):
        record(*args)
        args[0].flush()
        raise RuntimeError("interrupted settlement")

    monkeypatch.setattr(meter, "record", fail_after_insert)
    with pytest.raises(RuntimeError, match="interrupted settlement"):
        jobs._settle_success(jid, 2, result)
    _assert_no_output(jid)
    monkeypatch.setattr(meter, "record", record)
    assert jobs._settle_success(jid, 2, result) == JobStatus.SUCCEEDED
