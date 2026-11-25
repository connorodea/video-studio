"""Project creation receipts: real HTTP and migrated PostgreSQL, no media decoding required."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import func, select

from video_studio.db import StudioProject, Upload, UploadStatus, session_scope

pytestmark = pytest.mark.db
PROJECTS = "/v1/studio/projects"


def ready_upload(tenant_id):
    """Only project creation is exercised here; the source metadata is a fixture."""
    with session_scope() as db:
        upload = Upload(
            tenant_id=uuid.UUID(tenant_id),
            filename="recording.mp4",
            size_bytes=100,
            received_bytes=100,
            status=UploadStatus.READY,
            duration_ms=30_000,
            width=640,
            height=360,
            has_audio=True,
        )
        db.add(upload)
        db.flush()
        return str(upload.id)


def project_count(tenant_id):
    with session_scope() as db:
        return db.scalar(
            select(func.count()).select_from(StudioProject).where(StudioProject.tenant_id == uuid.UUID(tenant_id))
        )


def test_project_retry_replays_original_even_after_rename_or_source_expiry(client, make_tenant):
    tenant, auth = make_tenant()
    upload = ready_upload(tenant)
    headers = {**auth, "Idempotency-Key": "project-attempt"}
    body = {"upload_id": upload, "name": "Original", "folder": "/interviews/"}
    first = client.post(PROJECTS, json=body, headers=headers)
    assert first.status_code == 201, first.text
    project_id = first.json()["id"]

    # Simulate a lost success response, followed by a rename and source expiry.
    assert client.patch(f"{PROJECTS}/{project_id}", json={"name": "Renamed"}, headers=auth).status_code == 200
    with session_scope() as db:
        db.get(Upload, uuid.UUID(upload)).status = UploadStatus.DELETED
    replay = client.post(PROJECTS, json={**body, "folder": "/interviews"}, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == project_id and replay.json()["name"] == "Renamed"
    conflict = client.post(PROJECTS, json={**body, "name": "Different"}, headers=headers)
    assert conflict.status_code == 409, conflict.text
    assert project_count(tenant) == 1


def test_project_retry_after_no_creation_and_deleted_receipt(client, make_tenant):
    tenant, auth = make_tenant()
    upload = ready_upload(tenant)
    headers = {**auth, "Idempotency-Key": "retryable"}
    body = {"upload_id": upload}
    with session_scope() as db:
        db.get(Upload, uuid.UUID(upload)).status = UploadStatus.PENDING
    assert client.post(PROJECTS, json=body, headers=headers).status_code == 404
    assert project_count(tenant) == 0
    with session_scope() as db:
        db.get(Upload, uuid.UUID(upload)).status = UploadStatus.READY
    created = client.post(PROJECTS, json=body, headers=headers)
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    assert client.delete(f"{PROJECTS}/{project_id}", headers=auth).status_code == 200
    assert client.post(PROJECTS, json=body, headers=headers).status_code == 410
    assert project_count(tenant) == 1

    # A distinct intentional attempt may still create a new project.
    assert client.post(PROJECTS, json=body, headers={**auth, "Idempotency-Key": "new"}).status_code == 201
    assert project_count(tenant) == 2


def test_project_creation_keys_are_tenant_scoped_and_optional(client, make_tenant):
    first, first_auth = make_tenant("first")
    second, second_auth = make_tenant("second")
    first_upload, second_upload = ready_upload(first), ready_upload(second)
    headers = {**first_auth, "Idempotency-Key": "shared"}
    other_headers = {**second_auth, "Idempotency-Key": "shared"}
    a = client.post(PROJECTS, json={"upload_id": first_upload}, headers=headers)
    assert a.status_code == 201, a.text
    assert client.post(PROJECTS, json={"upload_id": first_upload}, headers=other_headers).status_code == 404
    b = client.post(PROJECTS, json={"upload_id": second_upload}, headers=other_headers)
    assert b.status_code == 201, b.text
    assert a.json()["id"] != b.json()["id"]
    assert client.post(
        PROJECTS, json={"upload_id": first_upload}, headers={**first_auth, "Idempotency-Key": ""}
    ).status_code == 422
    for _ in range(2):
        assert client.post(PROJECTS, json={"upload_id": first_upload}, headers=first_auth).status_code == 201
    assert project_count(first) == 3 and project_count(second) == 1


@pytest.mark.parametrize("different_payload", [False, True])
def test_concurrent_project_creations_do_not_duplicate_a_receipt(client, make_tenant, different_payload):
    tenant, auth = make_tenant()
    upload = ready_upload(tenant)
    headers = {**auth, "Idempotency-Key": "concurrent"}
    barrier = Barrier(2)

    def create(index):
        body = {"upload_id": upload, "name": f"Recording {index if different_payload else 0}"}
        barrier.wait(timeout=10)
        return client.post(PROJECTS, json=body, headers=headers)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(create, range(2)))
    expected = [201, 409] if different_payload else [201, 201]
    assert sorted([first.status_code, second.status_code]) == expected, (first.text, second.text)
    if not different_payload:
        assert first.json()["id"] == second.json()["id"]
    assert project_count(tenant) == 1
