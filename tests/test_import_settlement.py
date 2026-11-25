"""An imported source uses normal upload limits; only the winning attempt creates its project."""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from video_studio import jobs, upload_api
from video_studio.db import Job, JobStatus, StudioProject, StudioUsage, Upload, UploadStatus, session_scope, utcnow
from video_studio.ingest import part_path
from video_studio.quotas import PLANS
from video_studio.render import RenderError
from video_studio.studio import jobs as studio_jobs
from video_studio.studio import usage as meter

pytestmark = pytest.mark.db


def _setup(make_tenant, plan="business"):
    tid, _ = make_tenant("import-settlement", plan=plan)
    with session_scope() as db:
        job = Job(
            tenant_id=uuid.UUID(tid),
            topic="import",
            kind="studio_import",
            options={"url": "https://example.com/talk.mp4", "name": "Imported talk", "folder": "/imports"},
            status=JobStatus.RUNNING,
            attempts=2,
        )
        db.add(job)
        db.flush()
        return job.id, job.tenant_id


def _run(jid, monkeypatch, tmp_path, paths=None):
    with session_scope() as db:
        job = db.get(Job, jid)
        db.expunge(job)

    def download(url, dest, limit):
        assert url == job.options["url"] and limit > 4
        if paths is not None:
            paths.append(dest)
        dest.write_bytes(b"data")

    def complete(uid, tid, db):
        upload = db.get(Upload, uid)
        assert upload.tenant_id == tid and upload.status == UploadStatus.PENDING
        assert upload.received_bytes == upload.size_bytes == 4
        assert part_path(tmp_path, tid, uid).read_bytes() == b"data"
        upload.status = UploadStatus.READY
        upload.duration_ms = 3000
        upload.completed_at = utcnow()
        return SimpleNamespace(duration_ms=3000)

    monkeypatch.setattr(studio_jobs, "_get", download)
    monkeypatch.setattr(upload_api, "complete_upload", complete)
    ctx = SimpleNamespace(
        job=job,
        options=job.options,
        settings=SimpleNamespace(data_dir=tmp_path),
        dir=tmp_path / "job",
        stage=lambda *_: None,
        on_progress=lambda *_: None,
    )
    result = studio_jobs.run(ctx)
    assert not list(ctx.dir.glob("import-*"))
    return result


def _assert_no_project(jid):
    with session_scope() as db:
        job = db.get(Job, jid)
        assert db.scalars(select(StudioProject).where(StudioProject.tenant_id == job.tenant_id)).all() == []
        assert db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all() == []
        assert job.result is None


def test_import_defers_project_and_settles_once(make_tenant, monkeypatch, tmp_path):
    jid, tid = _setup(make_tenant)
    result = _run(jid, monkeypatch, tmp_path)
    _assert_no_project(jid)
    assert "project_id" not in result and "upload_id" not in result
    uid = uuid.UUID(result["_import_settlement"]["upload_id"])
    assert jobs._settle_success(jid, 2, result) == JobStatus.SUCCEEDED
    assert jobs._settle_success(jid, 2, result) == JobStatus.SUCCEEDED
    with session_scope() as db:
        child = db.scalars(select(StudioProject).where(StudioProject.tenant_id == tid)).one()
        assert (child.upload_id, child.name, child.folder, child.duration_ms) == (
            uid, "Imported talk", "/imports", 3000
        )
        stored = db.get(Job, jid).result
        assert stored["project_id"] == str(child.id) and stored["upload_id"] == str(uid)
        assert "_import_settlement" not in stored
        charge = db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).one()
        assert charge.project_id == child.id and charge.quantity == 0.05


@pytest.mark.parametrize("change", ["stale", "cancelled", "storage_failed"])
def test_losing_import_attempt_creates_no_project_or_usage(make_tenant, monkeypatch, tmp_path, change):
    jid, _ = _setup(make_tenant)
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
    _assert_no_project(jid)


@pytest.mark.parametrize("change", ["deleted", "foreign", "duration", "size", "missing", "invalid"])
def test_settlement_rejects_changed_or_invalid_upload(make_tenant, monkeypatch, tmp_path, change):
    jid, _ = _setup(make_tenant)
    result = _run(jid, monkeypatch, tmp_path)
    uid = uuid.UUID(result["_import_settlement"]["upload_id"])
    foreign = make_tenant("foreign-import")[0] if change == "foreign" else None
    with session_scope() as db:
        upload = db.get(Upload, uid)
        if change == "deleted":
            upload.status = UploadStatus.DELETED
        elif change == "foreign":
            upload.tenant_id = uuid.UUID(foreign)
        elif change == "duration":
            upload.duration_ms = 4000
        elif change == "size":
            upload.size_bytes = 5
        elif change == "missing":
            result.pop("_import_settlement")
        else:
            result["_import_settlement"]["upload_id"] = "not-a-uuid"
    assert jobs._settle_success(jid, 2, result) == JobStatus.FAILED
    _assert_no_project(jid)
    with session_scope() as db:
        assert db.get(Job, jid).error


@pytest.mark.parametrize("limit", ["pending", "storage"])
def test_import_respects_ordinary_upload_admission(make_tenant, monkeypatch, tmp_path, limit):
    jid, tid = _setup(make_tenant, plan="free")
    with session_scope() as db:
        if limit == "pending":
            db.add_all(Upload(tenant_id=tid, filename="held.mp4", size_bytes=1) for _ in range(upload_api.MAX_PENDING))
        else:
            db.add(
                Upload(
                    tenant_id=tid,
                    filename="held.mp4",
                    size_bytes=PLANS["free"].max_upload_storage_bytes,
                    status=UploadStatus.READY,
                    completed_at=utcnow(),
                )
            )
    match = "uploads are already in progress" if limit == "pending" else "upload storage"
    with pytest.raises(RenderError, match=match):
        _run(jid, monkeypatch, tmp_path)
    _assert_no_project(jid)
    with session_scope() as db:
        expected = upload_api.MAX_PENDING if limit == "pending" else 1
        assert len(db.scalars(select(Upload).where(Upload.tenant_id == tid)).all()) == expected


def test_import_usage_failure_rolls_back_project(make_tenant, monkeypatch, tmp_path):
    jid, _ = _setup(make_tenant)
    result = _run(jid, monkeypatch, tmp_path)
    record = meter.record

    def fail_after_insert(*args):
        record(*args)
        args[0].flush()
        raise RuntimeError("interrupted settlement")

    monkeypatch.setattr(meter, "record", fail_after_insert)
    with pytest.raises(RuntimeError, match="interrupted settlement"):
        jobs._settle_success(jid, 2, result)
    _assert_no_project(jid)
    monkeypatch.setattr(meter, "record", record)
    assert jobs._settle_success(jid, 2, result) == JobStatus.SUCCEEDED


def test_replacement_attempt_uses_private_staging_and_creates_one_project(make_tenant, monkeypatch, tmp_path):
    jid, tid = _setup(make_tenant)
    paths = []
    first = _run(jid, monkeypatch, tmp_path, paths)
    with session_scope() as db:
        db.get(Job, jid).attempts = 3
    second = _run(jid, monkeypatch, tmp_path, paths)
    assert len(paths) == 2 and paths[0].parent != paths[1].parent
    assert jobs._settle_success(jid, 2, first) == JobStatus.RUNNING
    _assert_no_project(jid)
    assert jobs._settle_success(jid, 3, second) == JobStatus.SUCCEEDED
    with session_scope() as db:
        child = db.scalars(select(StudioProject).where(StudioProject.tenant_id == tid)).one()
        assert str(child.upload_id) == second["_import_settlement"]["upload_id"]
        assert len(db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all()) == 1
        # Uploads have a separate lifecycle; the abandoned ready source is retained until normal expiry/deletion.
        assert len(db.scalars(select(Upload).where(Upload.tenant_id == tid)).all()) == 2


def test_import_does_not_overwrite_an_upload_changed_after_creation(make_tenant, monkeypatch, tmp_path):
    jid, tid = _setup(make_tenant)
    create = upload_api.create_upload

    def changed(body, tenant_id, db):
        created = create(body, tenant_id, db)
        db.get(Upload, created.id).received_bytes = 1
        db.commit()
        return created

    monkeypatch.setattr(upload_api, "create_upload", changed)
    with pytest.raises(RenderError, match="import upload changed"):
        _run(jid, monkeypatch, tmp_path)
    _assert_no_project(jid)
    with session_scope() as db:
        upload = db.scalars(select(Upload).where(Upload.tenant_id == tid)).one()
        assert upload.received_bytes == 1
        assert not part_path(tmp_path, tid, upload.id).exists()
