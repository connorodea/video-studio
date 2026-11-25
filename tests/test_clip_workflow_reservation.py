"""Durable workflow reservations through the real HTTP API and migrated PostgreSQL."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest

from tests.test_clip_workflows import PROJECTS, WORKFLOWS, due, finish_transcription
from tests.test_studio_project_creation import ready_upload
from video_studio.db import Job, JobStatus, StudioProject, session_scope, utcnow

pytestmark = pytest.mark.db


def _project(client, tenant, auth):
    response = client.post(PROJECTS, json={"upload_id": ready_upload(tenant)}, headers=auth)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _used(tenant, seconds):
    with session_scope() as db:
        db.add(
            Job(
                tenant_id=uuid.UUID(tenant),
                topic="previous successful render",
                status=JobStatus.SUCCEEDED,
                finished_at=utcnow(),
                result={"duration_ms": seconds * 1000},
            )
        )


def _start(client, auth, project, key):
    return client.post(
        f"{PROJECTS}/{project}/clip-workflows", json={}, headers={**auth, "Idempotency-Key": key}
    )


def _usage(client, auth):
    response = client.get("/v1/account", headers=auth)
    assert response.status_code == 200, response.text
    return response.json()["usage"]


def test_exact_remaining_budget_transfers_reservation_and_charges_only_actual_duration(client, make_tenant, monkeypatch):
    from video_studio.studio_api import advance_clip_workflows

    monkeypatch.setattr("video_studio.worker.enqueue", lambda _id: None)
    tenant, auth = make_tenant(plan="free")
    _used(tenant, 120)
    project = _project(client, tenant, auth)
    response = _start(client, auth, project, "exact-budget")
    assert response.status_code == 202, response.text
    workflow = response.json()
    replay = _start(client, auth, project, "exact-budget")
    assert replay.status_code == 202 and replay.json()["id"] == workflow["id"]
    usage = _usage(client, auth)
    assert usage["render_seconds_reserved"] == 180 and usage["render_seconds_used"] == 120
    assert usage["jobs_running"] == 1

    finish_transcription(workflow, project)
    usage = _usage(client, auth)
    assert usage["render_seconds_reserved"] == 180 and usage["jobs_running"] == 0
    advance_clip_workflows()
    response = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth)
    assert response.status_code == 200, response.text
    clip = response.json()
    assert clip["state"] == "clipping" and clip["clips_job_id"], clip
    usage = _usage(client, auth)
    assert usage["render_seconds_reserved"] == 180 and usage["jobs_running"] == 1

    with session_scope() as db:
        job = db.get(Job, uuid.UUID(clip["clips_job_id"]))
        job.status, job.finished_at, job.result = JobStatus.SUCCEEDED, utcnow(), {"duration_ms": 60_501}
    usage = _usage(client, auth)
    assert usage["render_seconds_used"] == 181 and usage["render_seconds_reserved"] == 0
    due(workflow)
    advance_clip_workflows()
    assert client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth).json()["state"] == "succeeded"


def test_competing_workflows_cannot_overbook_render_budget(client, make_tenant, monkeypatch):
    monkeypatch.setattr("video_studio.worker.enqueue", lambda _id: None)
    tenant, auth = make_tenant(plan="pro")
    _used(tenant, 5700)
    projects = [_project(client, tenant, auth), _project(client, tenant, auth)]
    barrier = Barrier(2)

    def submit(index):
        barrier.wait(timeout=10)
        return _start(client, auth, projects[index], f"competing-{index}")

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, range(2)))
    assert sorted(response.status_code for response in responses) == [202, 429], [r.text for r in responses]
    winner = next(i for i, response in enumerate(responses) if response.status_code == 202)
    denied = responses[1 - winner]
    assert "reserved" in denied.json()["detail"] and denied.headers["Retry-After"] == "30"
    assert _usage(client, auth)["render_seconds_reserved"] == 180
    _, other_auth = make_tenant(plan="free")
    assert _usage(client, other_auth)["render_seconds_reserved"] == 0
    cancelled = client.post(f"{WORKFLOWS}/{responses[winner].json()['id']}/cancel", headers=auth)
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled"
    assert _usage(client, auth)["render_seconds_reserved"] == 0
    retry = _start(client, auth, projects[1 - winner], f"competing-{1 - winner}")
    assert retry.status_code == 202, retry.text


@pytest.mark.parametrize("terminal", ["failed", "expired"])
def test_failed_or_expired_transcription_releases_pending_reservation(client, make_tenant, monkeypatch, terminal):
    from video_studio.studio_api import advance_clip_workflows

    monkeypatch.setattr("video_studio.worker.enqueue", lambda _id: None)
    tenant, auth = make_tenant(plan="free")
    project = _project(client, tenant, auth)
    response = _start(client, auth, project, terminal)
    assert response.status_code == 202, response.text
    workflow = response.json()
    assert _usage(client, auth)["render_seconds_reserved"] == 180
    if terminal == "expired":
        finish_transcription(workflow, project)
    with session_scope() as db:
        job = db.get(Job, uuid.UUID(workflow["transcribe_job_id"]))
        if terminal == "failed":
            job.status, job.error, job.finished_at = JobStatus.FAILED, "transcription failed", utcnow()
        else:
            job.finished_at = utcnow() - timedelta(hours=2)
    due(workflow)
    advance_clip_workflows()
    response = client.get(f"{WORKFLOWS}/{workflow['id']}", headers=auth)
    assert response.status_code == 200 and response.json()["state"] == "failed"
    assert response.json()["clips_job_id"] is None
    assert _usage(client, auth)["render_seconds_reserved"] == 0


def test_ready_transcript_workflow_reserves_only_native_job(client, make_tenant, monkeypatch):
    monkeypatch.setattr("video_studio.worker.enqueue", lambda _id: None)
    tenant, auth = make_tenant(plan="free")
    project = _project(client, tenant, auth)
    with session_scope() as db:
        db.get(StudioProject, uuid.UUID(project)).transcript = {"words": [{"text": "hello"}]}
    response = _start(client, auth, project, "ready")
    assert response.status_code == 202, response.text
    workflow = response.json()
    assert workflow["state"] == "clipping" and workflow["transcribe_job_id"] is None
    assert _usage(client, auth)["render_seconds_reserved"] == 180
    response = client.post(f"{WORKFLOWS}/{workflow['id']}/cancel", headers=auth)
    assert response.status_code == 200 and response.json()["state"] == "cancelled"
    assert _usage(client, auth)["render_seconds_reserved"] == 0
