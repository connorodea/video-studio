"""A transcription may publish project changes only with the winning successful attempt."""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from video_studio import jobs
from video_studio.db import Job, JobStatus, StudioProject, StudioUsage, session_scope, utcnow
from video_studio.studio import jobs as studio_jobs
from video_studio.studio import usage as meter

pytestmark = pytest.mark.db

OLD = {"words": [{"text": "old"}]}
NEW = {"words": [{"text": "new"}]}
CUT = {"segments": [[0, 500]]}


def _setup(make_tenant):
    tid, _ = make_tenant("transcript-settlement", plan="business")
    with session_scope() as db:
        project = StudioProject(tenant_id=uuid.UUID(tid), name="Recording", transcript=OLD, edl=CUT, duration_ms=1000)
        db.add(project)
        db.flush()
        job = Job(
            tenant_id=project.tenant_id,
            topic="transcription",
            kind="studio_transcribe",
            options={"project_id": str(project.id)},
            status=JobStatus.RUNNING,
            attempts=2,
        )
        db.add(job)
        db.flush()
        return job.id, project.id


def _run(jid, monkeypatch, tmp_path):
    with session_scope() as db:
        job = db.get(Job, jid)
        db.expunge(job)
    monkeypatch.setattr(studio_jobs, "locate", lambda *_: SimpleNamespace(duration_ms=2000))
    transcript = SimpleNamespace(words=["new"], language="en", model="tiny", to_json=lambda: NEW)
    monkeypatch.setattr(studio_jobs, "transcribe_source", lambda *_: transcript)
    monkeypatch.setattr(studio_jobs, "write_transcript_files", lambda *_: None)
    ctx = SimpleNamespace(job=job, settings=None, dir=tmp_path, stage=lambda *_: None, on_progress=lambda *_: None)
    return studio_jobs.run(ctx)


def _assert_unmodified(jid, pid):
    with session_scope() as db:
        project = db.get(StudioProject, pid)
        assert (project.transcript, project.edl, project.duration_ms) == (OLD, CUT, 1000)
        assert db.get(Job, jid).result is None
        assert db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all() == []


def test_runner_defers_project_update_and_success_settles_once(make_tenant, monkeypatch, tmp_path):
    jid, pid = _setup(make_tenant)
    result = _run(jid, monkeypatch, tmp_path)
    _assert_unmodified(jid, pid)
    assert jobs._settle_success(jid, 2, result) == JobStatus.SUCCEEDED
    assert jobs._settle_success(jid, 2, result) == JobStatus.SUCCEEDED
    with session_scope() as db:
        project = db.get(StudioProject, pid)
        assert (project.transcript, project.edl, project.duration_ms) == (NEW, None, 2000)
        stored = db.get(Job, jid).result
        assert stored == {k: v for k, v in result.items() if k != "_transcript_settlement"}
        assert len(db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all()) == 1


@pytest.mark.parametrize("change", ["stale", "cancelled", "storage_failed"])
def test_nonwinning_transcript_never_mutates_project(make_tenant, monkeypatch, tmp_path, change):
    jid, pid = _setup(make_tenant)
    result = _run(jid, monkeypatch, tmp_path)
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
    _assert_unmodified(jid, pid)


@pytest.mark.parametrize("change", ["edited", "deleted", "foreign", "missing_payload"])
def test_settlement_rejects_changed_or_invalid_project(make_tenant, monkeypatch, tmp_path, change):
    jid, pid = _setup(make_tenant)
    result = _run(jid, monkeypatch, tmp_path)
    with session_scope() as db:
        project = db.get(StudioProject, pid)
        if change == "edited":
            project.edl = {"segments": [[100, 900]]}
        elif change == "deleted":
            project.deleted_at = utcnow()
        elif change == "foreign":
            result["project_id"] = str(uuid.uuid4())
        else:
            result.pop("_transcript_settlement")
    assert jobs._settle_success(jid, 2, result) == JobStatus.FAILED
    with session_scope() as db:
        project = db.get(StudioProject, pid)
        assert project.transcript == OLD and project.duration_ms == 1000
        assert project.edl == ({"segments": [[100, 900]]} if change == "edited" else CUT)
        job = db.get(Job, jid)
        assert job.error and job.finished_at is not None and job.result is None
        assert db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all() == []


def test_meter_failure_rolls_back_project_and_result(make_tenant, monkeypatch, tmp_path):
    jid, pid = _setup(make_tenant)
    result = _run(jid, monkeypatch, tmp_path)
    record = meter.record

    def fail_after_insert(*args):
        record(*args)
        args[0].flush()
        raise RuntimeError("interrupted settlement")

    monkeypatch.setattr(meter, "record", fail_after_insert)
    with pytest.raises(RuntimeError, match="interrupted settlement"):
        jobs._settle_success(jid, 2, result)
    _assert_unmodified(jid, pid)
    monkeypatch.setattr(meter, "record", record)
    assert jobs._settle_success(jid, 2, result) == JobStatus.SUCCEEDED
