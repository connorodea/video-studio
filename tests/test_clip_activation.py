"""Native export receipt integration tests (real application and PostgreSQL)."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy.exc import SQLAlchemyError

from video_studio.db import Job, JobStatus, session_scope, utcnow
from video_studio.storage import job_dir

pytestmark = pytest.mark.db


def _bundle(tenant, data_dir, *, complete=True, kind="studio_clips", status=JobStatus.SUCCEEDED):
    with session_scope() as db:
        job = Job(
            tenant_id=uuid.UUID(str(tenant)),
            topic="activation",
            kind=kind,
            status=status,
            result={"kind": "studio_clips", "clips": [{"file": "clip-1.mp4"}]},
            finished_at=utcnow(),
        )
        db.add(job)
        db.flush()
        job_id = job.id
    directory = job_dir(data_dir, uuid.UUID(str(tenant)), job_id)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "clip-1.mp4").write_bytes(b"synthetic test fixture, not playable media")
    if complete:
        (directory / "clips.json").write_text(json.dumps({"clips": [{"file": "clip-1.mp4"}]}))
    return job_id, directory


def _summary(client, headers):
    response = client.get("/v1/account/clip-activation", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _confirm(client, headers, job_id):
    return client.post(
        f"/v1/jobs/{job_id}/clip-export-confirmation",
        headers=headers,
        json={"confirm_downloaded": True},
    )


def test_native_export_milestones(client, make_tenant, data_dir):
    tenant, headers = make_tenant()
    _, other_headers = make_tenant()
    job_id, directory = _bundle(tenant, data_dir, complete=False)
    links = f"/v1/jobs/{job_id}/files"
    confirmation = f"/v1/jobs/{job_id}/clip-export-confirmation"
    assert _confirm(client, headers, job_id).status_code == 409
    assert client.get(links, headers=headers).status_code == 503
    assert _summary(client, headers)["bundles_links_issued"] == 0
    (directory / "clips.json").write_text(json.dumps({"clips": [{"file": "clip-1.mp4"}]}))
    for _ in range(2):
        response = client.get(links, headers=headers)
        assert response.status_code == 200, response.text
        assert set(response.json()["files"]) == {"clip-1.mp4", "clips.json"}
    summary = _summary(client, headers)
    assert summary["bundles_links_issued"] == 1
    assert summary["bundles_download_confirmed"] == 0
    assert summary["first_download_confirmed_at"] is None
    assert _confirm(client, other_headers, job_id).status_code == 404
    assert _summary(client, other_headers)["bundles_links_issued"] == 0
    assert client.post(confirmation, headers=headers, json={"confirm_downloaded": False}).status_code == 422
    assert client.post(
        confirmation, headers=headers, json={"confirm_downloaded": True, "payment": True}
    ).status_code == 422
    first = _confirm(client, headers, job_id)
    assert first.status_code == 200, first.text
    assert _confirm(client, headers, job_id).json() == first.json()
    summary = _summary(client, headers)
    assert summary["bundles_download_confirmed"] == 1
    assert summary["first_download_confirmed_at"] == first.json()["download_confirmed_at"]
    assert summary["last_download_confirmed_at"] == summary["first_download_confirmed_at"]
    with session_scope() as db:
        db.get(Job, job_id).purged_at = utcnow()
    assert client.get(links, headers=headers).status_code == 410
    assert _confirm(client, headers, job_id).json() == first.json()
    second, _ = _bundle(tenant, data_dir)
    assert client.get(f"/v1/jobs/{second}/files", headers=headers).status_code == 200
    assert _confirm(client, headers, second).status_code == 200
    assert _summary(client, headers)["bundles_download_confirmed"] == 2


def test_non_native_and_running_jobs_cannot_confirm(client, make_tenant, data_dir):
    tenant, headers = make_tenant()
    for kind, status in [("video", JobStatus.SUCCEEDED), ("studio_clips", JobStatus.RUNNING)]:
        job_id, _ = _bundle(tenant, data_dir, kind=kind, status=status)
        assert _confirm(client, headers, job_id).status_code == 409
    assert _summary(client, headers)["bundles_links_issued"] == 0


def test_analytics_failure_does_not_block_valid_links(client, make_tenant, data_dir, monkeypatch):
    tenant, headers = make_tenant()
    job_id, _ = _bundle(tenant, data_dir)
    links = f"/v1/jobs/{job_id}/files"

    def unavailable(*args, **kwargs):
        raise SQLAlchemyError("receipt unavailable")

    with monkeypatch.context() as patch:
        patch.setattr("video_studio.clip_activation.record_links_issued", unavailable)
        assert client.get(links, headers=headers).status_code == 200
    assert _summary(client, headers)["bundles_links_issued"] == 0
    assert client.get(links, headers=headers).status_code == 200
    assert _summary(client, headers)["bundles_links_issued"] == 1


def test_concurrent_export_replays_are_single_receipts(client, make_tenant, data_dir):
    tenant, headers = make_tenant()
    job_id, _ = _bundle(tenant, data_dir)
    links = f"/v1/jobs/{job_id}/files"
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: client.get(links, headers=headers), range(4)))
        assert all(response.status_code == 200 for response in responses)
        responses = list(pool.map(lambda _: _confirm(client, headers, job_id), range(4)))
        assert all(response.status_code == 200 for response in responses)
    assert all(response.json() == responses[0].json() for response in responses)
    summary = _summary(client, headers)
    assert summary["bundles_links_issued"] == summary["bundles_download_confirmed"] == 1
