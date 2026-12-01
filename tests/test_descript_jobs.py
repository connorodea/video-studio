"""Public job reads and cancellation through Studio's real import producer and worker."""

import io
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx

from tests.upload_fixtures import needs_ffmpeg
from video_studio import worker
from video_studio.config import get_settings
from video_studio.db import Job, JobStatus, StudioProject, session_scope
from video_studio.jobs import execute
from video_studio.studio import jobs as studio_jobs

PATH = "/v1/descript/jobs"
NATIVE = "/v1/jobs"
STAMP = datetime(2026, 3, 15, 12, tzinfo=UTC)


def _seed(tenant_id, **fields):
    job_id = uuid4()
    with session_scope() as db:
        db.add(
            Job(
                id=job_id,
                tenant_id=UUID(tenant_id),
                topic="internal queue topic",
                **{"kind": "studio_import", **fields},
            )
        )
    return str(job_id)


def _submit(client, headers, monkeypatch):
    monkeypatch.setattr(worker, "enqueue", lambda job_id: None)
    response = client.post(
        "/v1/studio/media/import",
        headers=headers,
        json={"url": "https://media.example.com/source.wav?signature=hidden"},
    )
    assert response.status_code == 202, response.text
    return response.json()["id"]


def _list(client, headers, **params):
    response = client.get(PATH, headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_queued_import_cancellation_is_durable_and_idempotent(client, make_tenant, monkeypatch):
    tenant_id, headers = make_tenant()
    job_id = _submit(client, headers, monkeypatch)
    queued = client.get(f"{PATH}/{job_id}", headers=headers).json()
    assert queued == {
        "job_id": job_id,
        "job_type": "import/project_media",
        "job_state": "queued",
        "drive_id": tenant_id,
        "created_at": queued["created_at"],
    }
    assert _list(client, headers) == {"data": [queued], "pagination": {}}
    for _ in range(2):
        response = client.delete(f"{PATH}/{job_id}", headers=headers)
        assert response.status_code == 204 and response.content == b""
    assert execute(UUID(job_id), get_settings(), None, final_attempt=True) == JobStatus.CANCELLED
    cancelled = client.get(f"{PATH}/{job_id}", headers=headers).json()
    assert cancelled["job_state"] == "cancelled" and "stopped_at" in cancelled
    assert "result" not in cancelled
    native = client.get(f"{NATIVE}/{job_id}", headers=headers).json()
    assert native["status"] == "cancelled" and native["kind"] == "studio_import"
    assert isinstance(client.get(NATIVE, headers=headers).json(), list)


def test_running_cancellation_uses_the_next_worker_checkpoint(client, make_tenant, monkeypatch):
    _, headers = make_tenant()
    job_id = _submit(client, headers, monkeypatch)
    entered, release = threading.Event(), threading.Event()

    def download(url, dest, max_bytes):
        entered.set()
        assert release.wait(20)
        dest.write_bytes(b"media")

    monkeypatch.setattr(studio_jobs, "_get", download)
    with ThreadPoolExecutor(max_workers=1) as pool:
        run = pool.submit(execute, UUID(job_id), get_settings(), None, True)
        try:
            assert entered.wait(20)
            assert client.delete(f"{PATH}/{job_id}", headers=headers).status_code == 204
            running = client.get(f"{PATH}/{job_id}", headers=headers).json()
            assert running["job_state"] == "running"
            assert running["progress"] == {"label": "Downloading media", "percent": 5}
            assert "stopped_at" not in running and "result" not in running
            with session_scope() as db:
                assert db.get_one(Job, UUID(job_id)).cancel_requested
        finally:
            release.set()
        assert run.result(timeout=20) == JobStatus.CANCELLED
    assert client.get(f"{PATH}/{job_id}", headers=headers).json()["job_state"] == "cancelled"


@needs_ffmpeg
def test_real_import_reports_its_file_project_and_outcome(client, make_tenant, monkeypatch):
    from video_studio import studio_api

    _, headers = make_tenant()
    job_id = _submit(client, headers, monkeypatch)
    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(40000))
    monkeypatch.setattr(
        studio_jobs, "fetch_transport", httpx.MockTransport(lambda _: httpx.Response(200, content=audio.getvalue()))
    )
    # A late request races the native worker after the last cancellation checkpoint.
    make_project = studio_api.make_project

    def request_then_finish(*args, **kwargs):
        assert client.delete(f"{PATH}/{job_id}", headers=headers).status_code == 204
        return make_project(*args, **kwargs)

    monkeypatch.setattr(studio_api, "make_project", request_then_finish)
    assert execute(UUID(job_id), get_settings(), None, final_attempt=True) == JobStatus.SUCCEEDED
    response = client.get(f"{PATH}/{job_id}", headers=headers)
    assert response.status_code == 200 and "signature" not in response.text
    data = response.json()
    assert data["job_state"] == "stopped" and "stopped_at" in data and "progress" not in data
    assert data["result"] == {
        "status": "success",
        "media_status": {"source.wav": {"status": "success", "duration_seconds": 1.25}},
        "media_seconds_used": 2,
    }
    assert _list(client, headers, project_id=data["project_id"])["data"] == [data]
    assert client.get(f"/v1/descript/projects/{data['project_id']}", headers=headers).status_code == 200
    assert client.delete(f"{PATH}/{job_id}", headers=headers).status_code == 409


def test_failures_private_details_and_unsupported_jobs(client, make_tenant):
    own, headers = make_tenant()
    other, foreign_headers = make_tenant()
    url = "https://media.example.com/secret.mp4?credential=hidden"
    project_id = uuid4()
    with session_scope() as db:
        db.add(StudioProject(id=project_id, tenant_id=UUID(other), name="private"))
    failed = _seed(own, status=JobStatus.FAILED, error=url, finished_at=STAMP, result={"private": url})
    running = _seed(own, status=JobStatus.RUNNING, stage="private", detail=url, progress=0.2)
    bad_ref = _seed(own, status=JobStatus.SUCCEEDED, result={"project_id": str(project_id), "media_ms": 1000})
    wrong_kind = _seed(own, kind="studio_render")
    foreign = _seed(other)
    page = _list(client, headers)
    assert {r["job_id"] for r in page["data"]} == {failed, running, bad_ref}
    response = client.get(f"{PATH}/{failed}", headers=headers)
    assert response.json()["result"] == {"status": "error", "error_message": "The media import failed."}
    assert client.get(f"{PATH}/{running}", headers=headers).json()["progress"] == {
        "label": "Importing media",
        "percent": 20,
    }
    assert "credential" not in str(page) and "private" not in str(page)
    assert "project_id" not in client.get(f"{PATH}/{bad_ref}", headers=headers).json()
    assert _list(client, headers, project_id=str(project_id))["data"] == []
    for job_id in (wrong_kind, foreign, str(uuid4())):
        for method in (client.get, client.delete):
            response = method(f"{PATH}/{job_id}", headers=headers)
            assert response.status_code == 404 and response.json()["error"] == "not_found"
    assert client.get(f"{PATH}/{foreign}", headers=foreign_headers).json()["job_state"] == "queued"
    for job_type in ("import/drive_media", "agent", "publish"):
        assert _list(client, headers, type=job_type) == {"data": [], "pagination": {}}
    assert _list(client, headers, type="import/project_media") == page
    for method, path in ((client.get, PATH), (client.get, f"{PATH}/{failed}"), (client.delete, f"{PATH}/{failed}")):
        response = method(path)
        assert response.status_code == 401 and response.json()["error"] == "unauthorized"


def test_job_pages_preserve_window_and_scope_through_ties(client, make_tenant, monkeypatch):
    tenant, headers = make_tenant()
    _, other_headers = make_tenant()
    monkeypatch.setattr("video_studio.descript_jobs.utcnow", lambda: STAMP)
    ids = sorted((_seed(tenant, created_at=STAMP - timedelta(days=6)) for _ in range(4)), reverse=True)
    _seed(tenant, created_at=STAMP - timedelta(days=7))
    _seed(tenant, created_at=STAMP)
    page = _list(client, headers, limit=2)
    assert [r["job_id"] for r in page["data"]] == ids[:2]
    cursor = page["pagination"]["next_cursor"]
    monkeypatch.setattr("video_studio.descript_jobs.utcnow", lambda: STAMP + timedelta(days=2))
    with session_scope() as db:
        db.delete(db.get_one(Job, UUID(ids[1])))
    page = _list(client, headers, cursor=cursor, limit=100)
    assert [r["job_id"] for r in page["data"]] == ids[2:]
    assert page["pagination"] == {}
    for auth, filters in (
        (other_headers, {}),
        (headers, {"type": "agent"}),
        (headers, {"project_id": str(uuid4())}),
        (headers, {"created_before": STAMP.isoformat()}),
        (headers, {"created_after": (STAMP - timedelta(days=7)).isoformat()}),
    ):
        assert client.get(PATH, headers=auth, params={"cursor": cursor, **filters}).status_code == 400
    assert client.get(PATH, headers=headers, params={"cursor": cursor[:-4] + "AAAA"}).status_code == 400


def test_job_date_boundaries_and_request_validation(client, make_tenant, monkeypatch):
    tenant, headers = make_tenant()
    monkeypatch.setattr("video_studio.descript_jobs.utcnow", lambda: STAMP)
    stamps = [STAMP - timedelta(days=days) for days in (30, 20, 19)]
    ids = [_seed(tenant, created_at=stamp) for stamp in stamps]
    times = {"created_after": stamps[0].isoformat(), "created_before": stamps[2].isoformat()}
    assert [r["job_id"] for r in _list(client, headers, **times)["data"]] == [ids[1]]
    for params in (
        {"created_after": (stamps[0] - timedelta(seconds=1)).isoformat()},
        {"created_after": STAMP.date().isoformat()},
        {"created_before": "invalid"},
        {"created_after": stamps[2].isoformat(), "created_before": stamps[0].isoformat()},
        {"type": "studio_import"},
        {"project_id": "invalid"},
        {"limit": 0},
        {"limit": 101},
        {"cursor": ""},
    ):
        response = client.get(PATH, headers=headers, params=params)
        assert response.status_code == 400 and response.json()["error"] == "invalid_input"
    for method in (client.get, client.delete):
        assert method(f"{PATH}/invalid", headers=headers).status_code == 400


def test_native_and_public_job_schemas_are_distinct(client):
    paths = client.get("/openapi.json").json()["paths"]
    for path in ("/jobs", "/jobs/{job_id}"):
        public = paths["/v1/descript" + path]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        native = paths["/v1" + path]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        assert public != native
    assert "204" in paths[PATH + "/{job_id}"]["delete"]["responses"]
    assert "post" in paths[NATIVE + "/{job_id}/cancel"]
