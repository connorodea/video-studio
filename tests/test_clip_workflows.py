"""Native stage handoff on migrated PostgreSQL; broker and media jobs are not executed."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlalchemy import func, select

from tests.test_studio_project_creation import ready_upload
from video_studio.db import ClipWorkflow, Job, JobStatus, StudioProject, Upload, session_scope, utcnow

pytestmark = pytest.mark.db
PROJECTS = "/v1/studio/projects"
WORKFLOWS = "/v1/studio/clip-workflows"


def start(client, make_tenant, monkeypatch):
    monkeypatch.setattr("video_studio.worker.enqueue", lambda _id: None)
    tenant, auth = make_tenant(plan="free")
    upload = ready_upload(tenant)
    project = client.post(PROJECTS, json={"upload_id": upload}, headers=auth).json()["id"]
    url = f"{PROJECTS}/{project}/clip-workflows"
    headers = {**auth, "Idempotency-Key": "workflow-1"}
    response = client.post(url, json={}, headers=headers)
    assert response.status_code == 202, response.text
    return tenant, auth, upload, project, response.json()


def finish_transcription(workflow, project):
    with session_scope() as db:
        job = db.get(Job, uuid.UUID(workflow["transcribe_job_id"]))
        job.status, job.finished_at = JobStatus.SUCCEEDED, utcnow()
        db.get(StudioProject, uuid.UUID(project)).transcript = {"words": [{"text": "hello"}]}


def due(workflow):
    with session_scope() as db:
        db.get(ClipWorkflow, uuid.UUID(workflow["id"])).next_check_at = utcnow() - timedelta(seconds=1)


def test_handoff_is_durable_and_only_one_native_clip_job(client, make_tenant, monkeypatch):
    from video_studio.studio_api import advance_clip_workflows

    tenant, auth, upload, project, workflow = start(client, make_tenant, monkeypatch)
    url = f"{PROJECTS}/{project}/clip-workflows"
    replay = client.post(url, json={}, headers={**auth, "Idempotency-Key": "workflow-1"})
    assert replay.status_code == 202 and replay.json()["id"] == workflow["id"]
    conflict = client.post(url, json={"count": 2}, headers={**auth, "Idempotency-Key": "workflow-1"})
    assert conflict.status_code == 409
    _, other = make_tenant()
    assert client.get(f"{WORKFLOWS}/{workflow['id']}", headers=other).status_code == 404
    finish_transcription(workflow, project)
    assert client.delete(f"/v1/uploads/{upload}", headers=auth).status_code == 409
    # Expired uploads must also survive the gap with no native active job.
    from video_studio.config import get_settings
    from video_studio.ingest import expire_uploads
    from video_studio.quotas import READY_UPLOAD_TTL

    with session_scope() as db:
        db.get(Upload, uuid.UUID(upload)).completed_at = utcnow() - READY_UPLOAD_TTL - timedelta(seconds=1)
        db.flush()
        assert expire_uploads(db, get_settings(), uuid.UUID(tenant)) == 0
    barrier = Barrier(2)

    def run():
        barrier.wait(timeout=10)
        advance_clip_workflows()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: run(), range(2)))
    view = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()
    assert view["state"] == "clipping" and view["clips_job_id"]
    with session_scope() as db:
        assert db.scalar(
            select(func.count()).select_from(Job).where(Job.tenant_id == uuid.UUID(tenant), Job.kind == "studio_clips")
        ) == 1
        clip = db.get(Job, uuid.UUID(view["clips_job_id"]))
        clip.status, clip.finished_at = JobStatus.SUCCEEDED, utcnow()
    due(workflow)
    advance_clip_workflows()
    assert client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()["state"] == "succeeded"


def test_cancel_handoff_never_admits_clips(client, make_tenant, monkeypatch):
    from video_studio.studio_api import advance_clip_workflows

    tenant, auth, upload, project, workflow = start(client, make_tenant, monkeypatch)
    finish_transcription(workflow, project)
    response = client.post(f"{WORKFLOWS}/{workflow['id']}/cancel", headers=auth)
    assert response.status_code == 200 and response.json()["state"] == "cancelled"
    advance_clip_workflows()
    with session_scope() as db:
        assert db.scalar(
            select(func.count()).select_from(Job).where(Job.tenant_id == uuid.UUID(tenant), Job.kind == "studio_clips")
        ) == 0
    assert client.delete(f"/v1/uploads/{upload}", headers=auth).status_code == 200


def test_native_failure_is_visible_without_submitting_clips(client, make_tenant, monkeypatch):
    from video_studio.studio_api import advance_clip_workflows

    _, auth, upload, _, workflow = start(client, make_tenant, monkeypatch)
    with session_scope() as db:
        job = db.get(Job, uuid.UUID(workflow["transcribe_job_id"]))
        job.status, job.error, job.finished_at = JobStatus.FAILED, "speech provider unavailable", utcnow()
    advance_clip_workflows()
    view = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()
    assert view["state"] == "failed" and view["error"] == "speech provider unavailable"
    assert view["clips_job_id"] is None
    assert client.delete(f"/v1/uploads/{upload}", headers=auth).status_code == 200



def test_capacity_deferral_resumes_and_keeps_source(client, make_tenant, monkeypatch):
    from video_studio.studio_api import advance_clip_workflows

    tenant, auth, upload, project, workflow = start(client, make_tenant, monkeypatch)
    finish_transcription(workflow, project)
    with session_scope() as db:
        busy = Job(tenant_id=uuid.UUID(tenant), topic="another native job")
        db.add(busy)
        db.flush()
        busy_id = busy.id
    advance_clip_workflows()
    view = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()
    assert view["state"] == "waiting" and view["error"] == "concurrency limit reached"
    assert view["clips_job_id"] is None
    assert client.delete(f"/v1/uploads/{upload}", headers=auth).status_code == 409
    with session_scope() as db:
        busy = db.get(Job, busy_id)
        busy.status, busy.finished_at = JobStatus.CANCELLED, utcnow()
    due(workflow)
    advance_clip_workflows()
    view = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()
    assert view["state"] == "clipping" and view["clips_job_id"] and view["error"] is None


def test_crash_after_handoff_commit_uses_native_lost_job_recovery(client, make_tenant, monkeypatch):
    from video_studio.jobs import requeue_lost
    from video_studio.studio_api import advance_clip_workflows

    tenant, auth, _, project, workflow = start(client, make_tenant, monkeypatch)
    finish_transcription(workflow, project)

    def interrupted(_db, _job):
        raise RuntimeError("interrupted after commit before broker dispatch")

    with monkeypatch.context() as patch:
        patch.setattr("video_studio.studio_api._dispatch_prepared_job", interrupted)
        advance_clip_workflows()
    view = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()
    assert view["state"] == "clipping" and view["clips_job_id"]
    clip_id = uuid.UUID(view["clips_job_id"])
    with session_scope() as db:
        clip = db.get(Job, clip_id)
        assert clip.tenant_id == uuid.UUID(tenant) and clip.status == JobStatus.QUEUED
        clip.created_at = utcnow() - timedelta(hours=1)
    assert clip_id in requeue_lost(lost_after_s=60)
    due(workflow)
    advance_clip_workflows()
    assert client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()["clips_job_id"] == str(clip_id)
    with session_scope() as db:
        assert db.scalar(
            select(func.count()).select_from(Job).where(Job.tenant_id == uuid.UUID(tenant), Job.kind == "studio_clips")
        ) == 1


def test_expired_handoff_releases_source_and_does_not_start_clips(client, make_tenant, monkeypatch):
    from video_studio.studio_api import advance_clip_workflows

    _, auth, upload, project, workflow = start(client, make_tenant, monkeypatch)
    finish_transcription(workflow, project)
    with session_scope() as db:
        db.get(Job, uuid.UUID(workflow["transcribe_job_id"])).finished_at = utcnow() - timedelta(hours=2)
    advance_clip_workflows()
    view = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()
    assert view["state"] == "failed" and view["error"] == "clipping handoff expired"
    assert view["clips_job_id"] is None
    assert client.delete(f"/v1/uploads/{upload}", headers=auth).status_code == 200
