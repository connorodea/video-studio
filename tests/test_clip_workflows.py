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

    def interrupted(_job_id, _kind):
        raise RuntimeError("interrupted after commit before broker dispatch")

    with monkeypatch.context() as patch:
        patch.setattr("video_studio.studio_api._dispatch_workflow_stage", interrupted)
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


def test_cancel_queued_workflow_releases_source_and_is_idempotent(client, make_tenant, monkeypatch):
    _, auth, upload, _, workflow = start(client, make_tenant, monkeypatch)
    url = f"{WORKFLOWS}/{workflow['id']}/cancel"
    _, other = make_tenant()
    assert client.post(url, headers=other).status_code == 404
    for _ in range(2):
        response = client.post(url, headers=auth)
        assert response.status_code == 200 and response.json()["state"] == "cancelled"
        assert response.json()["cancel_pending"] is False
    with session_scope() as db:
        job = db.get(Job, uuid.UUID(workflow["transcribe_job_id"]))
        assert job.status == JobStatus.CANCELLED and job.cancel_requested and job.finished_at
    assert client.delete(f"/v1/uploads/{upload}", headers=auth).status_code == 200


def test_cancel_running_transcription_blocks_handoff_even_after_native_success(client, make_tenant, monkeypatch):
    from video_studio.studio_api import advance_clip_workflows

    tenant, auth, upload, project, workflow = start(client, make_tenant, monkeypatch)
    with session_scope() as db:
        db.get(Job, uuid.UUID(workflow["transcribe_job_id"])).status = JobStatus.RUNNING
    response = client.post(f"{WORKFLOWS}/{workflow['id']}/cancel", headers=auth)
    assert response.status_code == 200
    assert response.json()["state"] == "transcribing" and response.json()["cancel_pending"] is True
    assert client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()["cancel_pending"] is True
    assert client.delete(f"/v1/uploads/{upload}", headers=auth).status_code == 409
    finish_transcription(workflow, project)
    due(workflow)
    advance_clip_workflows()
    view = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()
    assert view["state"] == "cancelled" and view["clips_job_id"] is None
    assert view["cancel_pending"] is False
    with session_scope() as db:
        assert db.scalar(
            select(func.count()).select_from(Job).where(Job.tenant_id == uuid.UUID(tenant), Job.kind == "studio_clips")
        ) == 0
    assert client.delete(f"/v1/uploads/{upload}", headers=auth).status_code == 200


def test_workflow_cancel_targets_clip_job_after_handoff(client, make_tenant, monkeypatch):
    from video_studio.studio_api import advance_clip_workflows

    _, auth, upload, project, workflow = start(client, make_tenant, monkeypatch)
    finish_transcription(workflow, project)
    advance_clip_workflows()
    view = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()
    assert view["state"] == "clipping"
    response = client.post(f"{WORKFLOWS}/{workflow['id']}/cancel", headers=auth)
    assert response.status_code == 200 and response.json()["state"] == "cancelled"
    with session_scope() as db:
        assert db.get(Job, uuid.UUID(view["clips_job_id"])).status == JobStatus.CANCELLED
        assert db.get(Job, uuid.UUID(view["transcribe_job_id"])).status == JobStatus.SUCCEEDED
    assert client.delete(f"/v1/uploads/{upload}", headers=auth).status_code == 200


def test_workflow_cancel_preserves_completed_clips(client, make_tenant, monkeypatch):
    from video_studio.studio_api import advance_clip_workflows

    _, auth, _, project, workflow = start(client, make_tenant, monkeypatch)
    finish_transcription(workflow, project)
    advance_clip_workflows()
    view = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()
    with session_scope() as db:
        clip = db.get(Job, uuid.UUID(view["clips_job_id"]))
        clip.status, clip.finished_at = JobStatus.SUCCEEDED, utcnow()
    response = client.post(f"{WORKFLOWS}/{workflow['id']}/cancel", headers=auth)
    assert response.status_code == 200 and response.json()["state"] == "succeeded"
    assert response.json()["clips_job_id"] == view["clips_job_id"]


def test_cancel_racing_handoff_never_leaves_queued_clips(client, make_tenant, monkeypatch):
    from video_studio.studio_api import advance_clip_workflows

    tenant, auth, _, project, workflow = start(client, make_tenant, monkeypatch)
    finish_transcription(workflow, project)
    barrier = Barrier(2)

    def handoff():
        barrier.wait(timeout=10)
        advance_clip_workflows()

    def cancel():
        barrier.wait(timeout=10)
        return client.post(f"{WORKFLOWS}/{workflow['id']}/cancel", headers=auth)

    with ThreadPoolExecutor(max_workers=2) as pool:
        advance = pool.submit(handoff)
        cancellation = pool.submit(cancel)
        response = cancellation.result(timeout=20)
        advance.result(timeout=20)
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "cancelled"
    with session_scope() as db:
        jobs = db.scalars(
            select(Job).where(Job.tenant_id == uuid.UUID(tenant), Job.kind == "studio_clips")
        ).all()
        assert len(jobs) <= 1
        assert all(job.status == JobStatus.CANCELLED for job in jobs)


def test_active_workflow_protects_project_and_blocks_competing_stages(client, make_tenant, monkeypatch):
    _, auth, _, project, workflow = start(client, make_tenant, monkeypatch)
    url = f"{PROJECTS}/{project}"
    assert client.delete(url, headers=auth).status_code == 409
    assert client.post(f"{url}/transcribe", json={}, headers=auth).status_code == 409
    # Exercise the gap after native transcription has completed but before handoff.
    finish_transcription(workflow, project)
    assert client.post(f"{url}/clips", json={}, headers=auth).status_code == 409
    assert client.post(f"{url}/edits/undo", headers=auth).status_code == 409
    response = client.post(
        f"{url}/edits", json={"ops": [{"op": "delete_words", "from_word": 0, "to_word": 0}]}, headers=auth
    )
    assert response.status_code == 409, response.text
    assert client.patch(url, json={"name": "Renamed recording"}, headers=auth).status_code == 200
    assert client.get(url, headers=auth).status_code == 200
    assert client.post(f"{WORKFLOWS}/{workflow['id']}/cancel", headers=auth).json()["state"] == "cancelled"
    assert client.delete(url, headers=auth).status_code == 200


@pytest.mark.parametrize("stage", ["transcribe", "clips"])
def test_existing_native_stage_blocks_new_workflow(client, make_tenant, monkeypatch, stage):
    monkeypatch.setattr("video_studio.worker.enqueue", lambda _id: None)
    tenant, auth = make_tenant(plan="free")
    upload = ready_upload(tenant)
    project = client.post(PROJECTS, json={"upload_id": upload}, headers=auth).json()["id"]
    url = f"{PROJECTS}/{project}"
    if stage == "clips":
        with session_scope() as db:
            db.get(StudioProject, uuid.UUID(project)).transcript = {"words": [{"text": "hello"}]}
    native_headers = {**auth, "Idempotency-Key": "direct-stage"}
    native = client.post(f"{url}/{stage}", json={}, headers=native_headers)
    assert native.status_code == 202, native.text
    workflow_headers = {**auth, "Idempotency-Key": "workflow-after-native"}
    blocked = client.post(f"{url}/clip-workflows", json={}, headers=workflow_headers)
    assert blocked.status_code == 409, blocked.text
    assert client.post(f"/v1/jobs/{native.json()['id']}/cancel", headers=auth).status_code == 200
    accepted = client.post(f"{url}/clip-workflows", json={}, headers=workflow_headers)
    assert accepted.status_code == 202, accepted.text
    replay = client.post(f"{url}/{stage}", json={}, headers=native_headers)
    assert replay.status_code == 202 and replay.json()["id"] == native.json()["id"]


def test_direct_transcription_and_workflow_admission_are_serialized(client, make_tenant, monkeypatch):
    monkeypatch.setattr("video_studio.worker.enqueue", lambda _id: None)
    tenant, auth = make_tenant(plan="pro")
    upload = ready_upload(tenant)
    project = client.post(PROJECTS, json={"upload_id": upload}, headers=auth).json()["id"]
    url = f"{PROJECTS}/{project}"
    barrier = Barrier(2)

    def submit(stage):
        barrier.wait(timeout=10)
        return client.post(f"{url}/{stage}", json={}, headers={**auth, "Idempotency-Key": stage})

    with ThreadPoolExecutor(max_workers=2) as pool:
        direct = pool.submit(submit, "transcribe")
        workflow = pool.submit(submit, "clip-workflows")
        responses = [direct.result(timeout=20), workflow.result(timeout=20)]
    assert sorted(r.status_code for r in responses) == [202, 409], [r.text for r in responses]
    with session_scope() as db:
        assert db.scalar(
            select(func.count())
            .select_from(Job)
            .where(Job.tenant_id == uuid.UUID(tenant), Job.kind == "studio_transcribe")
        ) == 1

@pytest.mark.parametrize("stage", ["transcribe", "clips"])
def test_direct_stages_protect_the_current_cut_and_keep_replay(client, make_tenant, monkeypatch, stage):
    monkeypatch.setattr("video_studio.worker.enqueue", lambda _id: None)
    tenant, auth = make_tenant(plan="pro")
    upload = ready_upload(tenant)
    project = client.post(PROJECTS, json={"upload_id": upload}, headers=auth).json()["id"]
    url = f"{PROJECTS}/{project}"
    with session_scope() as db:
        db.get(StudioProject, uuid.UUID(project)).transcript = {"words": [{"text": "hello"}]}
    native_headers = {**auth, "Idempotency-Key": "first-stage"}
    native = client.post(f"{url}/{stage}", json={}, headers=native_headers)
    assert native.status_code == 202, native.text
    job_id = native.json()["id"]
    # A replay must not be mistaken for a second active job.
    replay = client.post(f"{url}/{stage}", json={}, headers=native_headers)
    assert replay.status_code == 202 and replay.json()["id"] == job_id
    with session_scope() as db:
        db.get(Job, uuid.UUID(job_id)).status = JobStatus.RUNNING
    assert client.delete(url, headers=auth).status_code == 409
    assert client.post(f"{url}/edits", json={"ops": [{"op": "reset"}]}, headers=auth).status_code == 409
    assert client.post(f"{url}/edits/undo", headers=auth).status_code == 409
    assert client.post(f"{url}/transcribe", json={}, headers=auth).status_code == 409
    # Two clip bundles are readers of the same protected cut; quota admission
    # remains responsible for allowing/denying additional bundles.
    another_clip = client.post(f"{url}/clips", json={}, headers=auth)
    assert another_clip.status_code == (202 if stage == "clips" else 409), another_clip.text
    if stage == "clips":
        assert client.post(f"/v1/jobs/{another_clip.json()['id']}/cancel", headers=auth).status_code == 200
    with session_scope() as db:
        job = db.get(Job, uuid.UUID(job_id))
        job.status, job.finished_at = JobStatus.SUCCEEDED, utcnow()
    assert client.delete(url, headers=auth).status_code == 200


def test_direct_transcription_and_clips_cannot_be_admitted_together(client, make_tenant, monkeypatch):
    monkeypatch.setattr("video_studio.worker.enqueue", lambda _id: None)
    tenant, auth = make_tenant(plan="pro")
    upload = ready_upload(tenant)
    project = client.post(PROJECTS, json={"upload_id": upload}, headers=auth).json()["id"]
    with session_scope() as db:
        db.get(StudioProject, uuid.UUID(project)).transcript = {"words": [{"text": "hello"}]}
    barrier = Barrier(2)

    def submit(stage):
        barrier.wait(timeout=10)
        return client.post(
            f"{PROJECTS}/{project}/{stage}", json={}, headers={**auth, "Idempotency-Key": stage}
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(submit, "transcribe")
        second = pool.submit(submit, "clips")
        responses = [first.result(timeout=20), second.result(timeout=20)]
    assert sorted(r.status_code for r in responses) == [202, 409], [r.text for r in responses]
    with session_scope() as db:
        assert db.scalar(
            select(func.count())
            .select_from(Job)
            .where(Job.tenant_id == uuid.UUID(tenant), Job.kind.in_(("studio_transcribe", "studio_clips")))
        ) == 1


def test_workflow_discovery_without_saved_browser_state(client, make_tenant, monkeypatch):
    tenant, auth, _, project, first = start(client, make_tenant, monkeypatch)
    assert client.post(f"{WORKFLOWS}/{first['id']}/cancel", headers=auth).status_code == 200
    settings = {"count": 2, "min_seconds": 11, "max_seconds": 37, "caption_style": None}
    second = client.post(
        f"{PROJECTS}/{project}/clip-workflows", json=settings, headers={**auth, "Idempotency-Key": "workflow-2"}
    )
    assert second.status_code == 202, second.text
    second = second.json()
    assert second["settings"] == settings
    _, foreign_auth, _, _, foreign = start(client, make_tenant, monkeypatch)
    with session_scope() as db:
        # Exact timestamp ties must not omit a workflow from subsequent pages.
        timestamp = utcnow()
        for item in (first, second):
            db.get(ClipWorkflow, uuid.UUID(item["id"])).created_at = timestamp
    expected = sorted([first["id"], second["id"]], reverse=True)
    page = client.get(WORKFLOWS, params={"project_id": project, "limit": 1}, headers=auth)
    assert page.status_code == 200, page.text
    assert [item["id"] for item in page.json()] == expected[:1]
    next_page = client.get(
        WORKFLOWS, params={"project_id": project, "limit": 1, "before": expected[0]}, headers=auth
    )
    assert next_page.status_code == 200
    assert [item["id"] for item in next_page.json()] == expected[1:]
    assert client.get(WORKFLOWS, params={"before": expected[1]}, headers=auth).json() == []
    assert [item["id"] for item in client.get(WORKFLOWS, headers=auth).json()] == expected
    active = client.get(WORKFLOWS, params={"active_only": True}, headers=auth)
    assert [item["id"] for item in active.json()] == [second["id"]]
    assert "creation_key" not in active.json()[0] and "options" not in active.json()[0]
    assert active.json()[0]["settings"] == settings
    assert client.get(f"{WORKFLOWS}/{second['id']}", headers=auth).json()["settings"] == settings
    assert client.get(WORKFLOWS, params={"before": foreign["id"]}, headers=auth).status_code == 404
    assert client.get(WORKFLOWS, params={"project_id": project}, headers=foreign_auth).json() == []
    assert client.get(WORKFLOWS, params={"limit": 101}, headers=auth).status_code == 422
    # An active-only anchor can settle before the next page; it remains a valid cursor.
    assert client.post(f"{WORKFLOWS}/{second['id']}/cancel", headers=auth).status_code == 200
    settled = client.get(WORKFLOWS, params={"active_only": True, "before": second["id"]}, headers=auth)
    assert settled.status_code == 200 and settled.json() == []


def test_workflow_discovery_matches_detail_and_survives_soft_deletion(client, make_tenant, monkeypatch):
    _, auth, upload, project, workflow = start(client, make_tenant, monkeypatch)
    with session_scope() as db:
        job = db.get(Job, uuid.UUID(workflow["transcribe_job_id"]))
        job.status = JobStatus.RUNNING
    pending = client.post(f"{WORKFLOWS}/{workflow['id']}/cancel", headers=auth)
    assert pending.status_code == 200 and pending.json()["cancel_pending"]
    listed = client.get(WORKFLOWS, params={"active_only": True}, headers=auth)
    detail = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth)
    assert listed.status_code == 200 and detail.status_code == 200
    assert listed.json() == [detail.json()]
    with session_scope() as db:
        job = db.get(Job, uuid.UUID(workflow["transcribe_job_id"]))
        job.status, job.finished_at = JobStatus.CANCELLED, utcnow()
    settled = client.post(f"{WORKFLOWS}/{workflow['id']}/cancel", headers=auth)
    assert settled.status_code == 200 and settled.json()["state"] == "cancelled"
    assert client.delete(f"{PROJECTS}/{project}", headers=auth).status_code == 200
    assert client.delete(f"/v1/uploads/{upload}", headers=auth).status_code == 200
    history = client.get(WORKFLOWS, params={"project_id": project}, headers=auth)
    assert history.status_code == 200 and history.json() == [settled.json()]
    assert not history.json()[0]["cancel_pending"]


@pytest.mark.parametrize("transcript_ready", [False, True])
def test_initial_broker_error_preserves_accepted_workflow(client, make_tenant, monkeypatch, transcript_ready):
    from video_studio.jobs import requeue_lost

    tenant, auth = make_tenant(plan="free")
    upload = ready_upload(tenant)
    project = client.post(PROJECTS, json={"upload_id": upload}, headers=auth).json()["id"]
    if transcript_ready:
        with session_scope() as db:
            db.get(StudioProject, uuid.UUID(project)).transcript = {"words": [{"text": "hello"}]}
    attempts = []

    def unavailable(job_id):
        attempts.append(job_id)
        raise OSError("broker unavailable")

    monkeypatch.setattr("video_studio.worker.enqueue", unavailable)
    url = f"{PROJECTS}/{project}/clip-workflows"
    headers = {**auth, "Idempotency-Key": "broker-outage"}
    first = client.post(url, json={}, headers=headers)
    assert first.status_code == 202, first.text
    workflow = first.json()
    pointer = "clips_job_id" if transcript_ready else "transcribe_job_id"
    job_id = uuid.UUID(workflow[pointer])
    assert workflow["state"] == ("clipping" if transcript_ready else "transcribing")
    replay = client.post(url, json={}, headers=headers)
    assert replay.status_code == 202 and replay.json()["id"] == workflow["id"]
    assert replay.json()[pointer] == str(job_id)
    assert attempts == [job_id]
    with session_scope() as db:
        job = db.get(Job, job_id)
        assert job.status == JobStatus.QUEUED and job.error is None and job.finished_at is None
        assert db.scalar(select(func.count()).select_from(Job).where(Job.tenant_id == uuid.UUID(tenant))) == 1
        job.created_at = utcnow() - timedelta(hours=1)
    assert client.delete(f"/v1/uploads/{upload}", headers=auth).status_code == 409
    assert job_id in requeue_lost(lost_after_s=60)
    assert job_id not in requeue_lost(lost_after_s=60)
    cancelled = client.post(f"{WORKFLOWS}/{workflow['id']}/cancel", headers=auth)
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled"


def test_lost_broker_ack_does_not_overwrite_native_claim(client, make_tenant, monkeypatch):
    tenant, auth = make_tenant(plan="free")
    upload = ready_upload(tenant)
    project = client.post(PROJECTS, json={"upload_id": upload}, headers=auth).json()["id"]
    attempts = []

    def claimed_then_timeout(job_id):
        attempts.append(job_id)
        with session_scope() as db:
            job = db.get(Job, job_id)
            job.status = JobStatus.RUNNING
            job.started_at = job.heartbeat_at = utcnow()
            job.attempts = 1
        raise TimeoutError("delivery accepted, acknowledgement lost")

    monkeypatch.setattr("video_studio.worker.enqueue", claimed_then_timeout)
    url = f"{PROJECTS}/{project}/clip-workflows"
    headers = {**auth, "Idempotency-Key": "lost-broker-ack"}
    response = client.post(url, json={}, headers=headers)
    assert response.status_code == 202, response.text
    workflow = response.json()
    job_id = uuid.UUID(workflow["transcribe_job_id"])
    with session_scope() as db:
        job = db.get(Job, job_id)
        assert job.status == JobStatus.RUNNING and job.error is None and job.finished_at is None
        assert job.attempts == 1
    replay = client.post(url, json={}, headers=headers)
    assert replay.status_code == 202 and replay.json()["transcribe_job_id"] == str(job_id)
    assert attempts == [job_id]


def test_broker_error_during_handoff_recovers_same_clip_job(client, make_tenant, monkeypatch):
    from video_studio.jobs import requeue_lost
    from video_studio.studio_api import advance_clip_workflows

    tenant, auth, upload, project, workflow = start(client, make_tenant, monkeypatch)
    finish_transcription(workflow, project)
    attempts = []

    def unavailable(job_id):
        attempts.append(job_id)
        raise OSError("broker unavailable")

    monkeypatch.setattr("video_studio.worker.enqueue", unavailable)
    advance_clip_workflows()
    view = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()
    assert view["state"] == "clipping" and view["clips_job_id"]
    job_id = uuid.UUID(view["clips_job_id"])
    assert attempts == [job_id]
    with session_scope() as db:
        job = db.get(Job, job_id)
        assert job.status == JobStatus.QUEUED and job.finished_at is None
        job.created_at = utcnow() - timedelta(hours=1)
    assert job_id in requeue_lost(lost_after_s=60)
    due(workflow)
    advance_clip_workflows()
    again = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()
    assert again["state"] == "clipping" and again["clips_job_id"] == str(job_id)
    assert attempts == [job_id]
    assert client.delete(f"/v1/uploads/{upload}", headers=auth).status_code == 409
    with session_scope() as db:
        assert db.scalar(
            select(func.count()).select_from(Job).where(Job.tenant_id == uuid.UUID(tenant), Job.kind == "studio_clips")
        ) == 1


def test_reconcile_exception_defers_failed_workflow_without_blocking_another_tenant(client, make_tenant, monkeypatch):
    from video_studio import studio_api

    _, first_auth, _, first_project, first = start(client, make_tenant, monkeypatch)
    _, second_auth, _, second_project, second = start(client, make_tenant, monkeypatch)
    finish_transcription(first, first_project)
    finish_transcription(second, second_project)
    first_id = uuid.UUID(first["id"])
    second_id = uuid.UUID(second["id"])
    before = utcnow()
    with session_scope() as db:
        db.get(ClipWorkflow, first_id).next_check_at = before - timedelta(minutes=2)
        db.get(ClipWorkflow, second_id).next_check_at = before - timedelta(minutes=1)
    original = studio_api._advance_clip_workflow
    failures = []

    def interrupted(db, workflow_id, tenant_id):
        if workflow_id == first_id:
            failures.append(workflow_id)
            row = db.get(ClipWorkflow, workflow_id)
            row.state = "failed"  # Must roll back before deferral.
            row.next_check_at = utcnow() + timedelta(hours=1)
            raise RuntimeError("simulated reconciliation failure")
        return original(db, workflow_id, tenant_id)

    with monkeypatch.context() as patch:
        patch.setattr(studio_api, "_advance_clip_workflow", interrupted)
        studio_api.advance_clip_workflows()
        assert client.get(f"{WORKFLOWS}/{first_id}", headers=first_auth).json()["state"] == "transcribing"
        assert client.get(f"{WORKFLOWS}/{second_id}", headers=second_auth).json()["state"] == "clipping"
        with session_scope() as db:
            deferred_until = db.get(ClipWorkflow, first_id).next_check_at
            assert before < deferred_until < before + timedelta(minutes=2)
        studio_api.advance_clip_workflows()
        assert failures == [first_id]
    due(first)
    studio_api.advance_clip_workflows()
    assert client.get(f"{WORKFLOWS}/{first_id}", headers=first_auth).json()["state"] == "clipping"


@pytest.mark.parametrize("settled_state", ["clipping", "cancelled"])
def test_reconcile_error_after_commit_preserves_newer_workflow_state(client, make_tenant, monkeypatch, settled_state):
    from video_studio import studio_api

    _, _, _, _, workflow = start(client, make_tenant, monkeypatch)
    workflow_id = uuid.UUID(workflow["id"])
    now = utcnow()
    old_due = now - timedelta(minutes=1)
    expected_due = now + timedelta(minutes=5) if settled_state == "clipping" else old_due
    with session_scope() as db:
        db.get(ClipWorkflow, workflow_id).next_check_at = old_due
    original = studio_api._advance_clip_workflow

    def committed_then_failed(db, ident, tenant_id):
        if ident != workflow_id:
            return original(db, ident, tenant_id)
        row = db.get(ClipWorkflow, ident)
        row.state = settled_state
        row.next_check_at = expected_due
        db.commit()
        raise RuntimeError("simulated failure after committed change")

    monkeypatch.setattr(studio_api, "_advance_clip_workflow", committed_then_failed)
    studio_api.advance_clip_workflows()
    with session_scope() as db:
        row = db.get(ClipWorkflow, workflow_id)
        assert row.state == settled_state and row.next_check_at == expected_due


@pytest.mark.parametrize(
    ("duration_ms", "has_audio", "status_code", "detail"),
    [
        (30_000, False, 409, "audio track"),
        (19_999, True, 422, "shorter than min_seconds"),
    ],
)
def test_impossible_source_rejected_without_workflow_or_job(
    client, make_tenant, monkeypatch, duration_ms, has_audio, status_code, detail
):
    queued = []
    monkeypatch.setattr("video_studio.worker.enqueue", queued.append)
    tenant, auth = make_tenant(plan="free")
    upload_id = ready_upload(tenant)
    with session_scope() as db:
        upload = db.get(Upload, uuid.UUID(upload_id))
        upload.duration_ms, upload.has_audio = duration_ms, has_audio
    project = client.post(PROJECTS, json={"upload_id": upload_id}, headers=auth)
    assert project.status_code == 201, project.text
    response = client.post(
        f"{PROJECTS}/{project.json()['id']}/clip-workflows",
        json={},
        headers={**auth, "Idempotency-Key": "preflight-1"},
    )
    assert response.status_code == status_code, response.text
    assert detail in response.json()["detail"]
    assert not queued
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(Job).where(Job.tenant_id == uuid.UUID(tenant))) == 0
        assert (
            db.scalar(select(func.count()).select_from(ClipWorkflow).where(ClipWorkflow.tenant_id == uuid.UUID(tenant)))
            == 0
        )


@pytest.mark.parametrize(("duration_ms", "has_audio"), [(20_000, True), (None, None)])
def test_workflow_preflight_preserves_boundary_and_legacy_unknown_metadata(
    client, make_tenant, monkeypatch, duration_ms, has_audio
):
    queued = []
    monkeypatch.setattr("video_studio.worker.enqueue", queued.append)
    tenant, auth = make_tenant(plan="free")
    upload_id = ready_upload(tenant)
    with session_scope() as db:
        upload = db.get(Upload, uuid.UUID(upload_id))
        upload.duration_ms, upload.has_audio = duration_ms, has_audio
    project = client.post(PROJECTS, json={"upload_id": upload_id}, headers=auth)
    assert project.status_code == 201, project.text
    response = client.post(
        f"{PROJECTS}/{project.json()['id']}/clip-workflows",
        json={},
        headers={**auth, "Idempotency-Key": "preflight-2"},
    )
    assert response.status_code == 202, response.text
    workflow = response.json()
    assert workflow["state"] == "transcribing"
    assert queued == [uuid.UUID(workflow["transcribe_job_id"])]

def _edited_cut_for_clipping(duration_ms):
    from video_studio.edit_ops import Edl, Segment

    first = duration_ms // 2
    return Edl(
        30_000,
        (Segment(0, first, 0), Segment(30_000 - (duration_ms - first), 30_000, first)),
        (),
    ).to_json()


@pytest.mark.parametrize("route", ["clips", "clip-workflows"])
@pytest.mark.parametrize("cut_ms", [19_999, 20_000, 25_000])
def test_native_clip_admission_checks_actual_edited_cut(
    client, make_tenant, monkeypatch, route, cut_ms
):
    queued = []
    monkeypatch.setattr("video_studio.worker.enqueue", queued.append)
    tenant, auth = make_tenant(plan="free")
    upload = ready_upload(tenant)
    project = client.post(PROJECTS, json={"upload_id": upload}, headers=auth)
    assert project.status_code == 201, project.text
    project_id = uuid.UUID(project.json()["id"])
    with session_scope() as db:
        row = db.get(StudioProject, project_id)
        row.transcript = {"words": [{"text": "hello"}]}
        cut = _edited_cut_for_clipping(cut_ms)
        # The worker computes its timeline from the kept spans, not this summary.
        cut["duration_ms"] = 30_000
        row.edl = cut
    url = f"{PROJECTS}/{project_id}/{route}"
    headers = {**auth, "Idempotency-Key": "edited-cut"}
    response = client.post(url, json={}, headers=headers)
    if cut_ms < 20_000:
        assert response.status_code == 422, response.text
        assert "edited cut is shorter" in response.json()["detail"]
        assert not queued
    else:
        assert response.status_code == 202, response.text
        result = response.json()
        job_id = uuid.UUID(result["clips_job_id"] if route == "clip-workflows" else result["id"])
        assert queued == [job_id]
        # Simulate a later stored cut change; an exact accepted request must
        # still replay the original identity rather than create a new job.
        with session_scope() as db:
            db.get(StudioProject, project_id).edl = _edited_cut_for_clipping(10_000)
        replay = client.post(url, json={}, headers=headers)
        assert replay.status_code == 202 and replay.json()["id"] == result["id"]
        assert queued == [job_id]
    expected_jobs = int(cut_ms >= 20_000)
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(Job).where(Job.tenant_id == uuid.UUID(tenant))) == expected_jobs
        assert db.scalar(
            select(func.count()).select_from(ClipWorkflow).where(ClipWorkflow.tenant_id == uuid.UUID(tenant))
        ) == (expected_jobs if route == "clip-workflows" else 0)


@pytest.mark.parametrize("route", ["clips", "clip-workflows"])
def test_malformed_stored_clip_cut_returns_actionable_conflict(client, make_tenant, monkeypatch, route):
    queued = []
    monkeypatch.setattr("video_studio.worker.enqueue", queued.append)
    tenant, auth = make_tenant(plan="free")
    upload = ready_upload(tenant)
    project = client.post(PROJECTS, json={"upload_id": upload}, headers=auth)
    assert project.status_code == 201, project.text
    project_id = uuid.UUID(project.json()["id"])
    with session_scope() as db:
        row = db.get(StudioProject, project_id)
        row.transcript = {"words": [{"text": "hello"}]}
        row.edl = {"segments": []}
    response = client.post(
        f"{PROJECTS}/{project_id}/{route}", json={}, headers={**auth, "Idempotency-Key": "invalid-cut"}
    )
    assert response.status_code == 409, response.text
    assert "reset its edits" in response.json()["detail"]
    assert not queued
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(Job).where(Job.tenant_id == uuid.UUID(tenant))) == 0
        assert db.scalar(
            select(func.count()).select_from(ClipWorkflow).where(ClipWorkflow.tenant_id == uuid.UUID(tenant))
        ) == 0


def test_short_cut_at_handoff_fails_without_clip_job_or_remaining_reservation(client, make_tenant, monkeypatch):
    from video_studio.db import Tenant
    from video_studio.studio_api import advance_clip_workflows
    from video_studio.usage import current_usage

    tenant, auth, _, project, workflow = start(client, make_tenant, monkeypatch)
    finish_transcription(workflow, project)
    with session_scope() as db:
        db.get(StudioProject, uuid.UUID(project)).edl = _edited_cut_for_clipping(10_000)
    due(workflow)
    advance_clip_workflows()
    view = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth)
    assert view.status_code == 200, view.text
    assert view.json()["state"] == "failed"
    assert "edited cut is shorter" in view.json()["error"]
    assert view.json()["clips_job_id"] is None
    with session_scope() as db:
        assert db.scalar(
            select(func.count()).select_from(Job).where(Job.tenant_id == uuid.UUID(tenant), Job.kind == "studio_clips")
        ) == 0
        assert current_usage(db, db.get(Tenant, uuid.UUID(tenant)), utcnow()).render_seconds_reserved == 0
