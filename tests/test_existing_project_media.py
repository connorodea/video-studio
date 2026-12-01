"""Append owned sources to an existing edited project through the public import route."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select

from tests.test_descript_import import _asr, _wav
from tests.test_source_composition import _source, needs_ffmpeg
from video_studio import worker
from video_studio.config import get_settings
from video_studio.db import (
    Job,
    JobStatus,
    StudioProject,
    StudioProjectSource,
    StudioUsage,
    Upload,
    UploadStatus,
    session_scope,
)
from video_studio.edit_ops import Word
from video_studio.ingest import source_path
from video_studio.jobs import RetryableJobError, execute
from video_studio.providers import netguard
from video_studio.studio import comp_import, jobs

POST = "/v1/descript/jobs/import/project_media"


@pytest.fixture
def project(make_tenant, monkeypatch):
    tenant, auth = make_tenant()
    tenant = UUID(tenant)
    data = _wav()
    with session_scope() as db:
        original = Upload(
            tenant_id=tenant,
            filename="Z original.wav",
            status=UploadStatus.READY,
            duration_ms=1000,
            size_bytes=len(data),
            received_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            has_audio=True,
            container="wav",
        )
        db.add(original)
        db.flush()
        path = source_path(get_settings().data_dir, tenant, original.id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        p = StudioProject(
            tenant_id=tenant,
            name="Edited",
            folder="/Owned",
            upload_id=original.id,
            duration_ms=1000,
            transcript={"words": [["keep", 0, 500]]},
            edl={"duration_ms": 500},
        )
        db.add(p)
        db.flush()
        result = tenant, auth, p.id, original.id
    monkeypatch.setattr(worker, "enqueue", lambda *_: None)
    monkeypatch.setattr(netguard, "public_addresses", lambda *_: ["93.184.216.34"])
    return result


def body(pid, *names):
    return {
        "project_id": str(pid),
        "add_media": {n: {"url": f"https://fixture.test/{i}?sig=test-private"} for i, n in enumerate(names)},
    }


@needs_ffmpeg
def test_public_batch_adds_sources_without_changing_the_cut(client, make_tenant, project, tmp_path, monkeypatch):
    tenant, auth, pid, original = project
    _, foreign = make_tenant()
    headers = {**auth, "Idempotency-Key": "preserve-edits"}
    req = body(pid, "A.mp4", "B #2.wav")
    req.update(
        project_name="Ignored",
        folder_name="Unrelated",
        workspace_name="Personal",
        team_access="view",
        callback_url="https://callback.test/done?token=callback-private",
    )
    req["add_media"]["A.mp4"]["language"] = "fr"
    req["add_media"]["B #2.wav"]["language"] = "en"
    queued = client.post(POST, headers=headers, json=req)
    assert queued.status_code == 201, queued.text
    receipt = queued.json()
    jid = UUID(receipt["job_id"])
    assert receipt["project_id"] == str(pid) and receipt["drive_id"] == str(tenant)
    assert client.get(f"/v1/descript/jobs/{jid}", headers=foreign).status_code == 404
    assert client.post(POST, headers=foreign, json=req).status_code == 404
    assert client.get(f"/v1/descript/projects/{pid}", headers=auth).json()["media_files"].keys() == {"Z original.wav"}
    assert client.post(POST, headers=headers, json=req).json() == receipt
    assert (
        client.post(POST, headers=headers, json={**req, "callback_url": "https://callback.test/other"}).status_code
        == 409
    )
    assert client.post(POST, headers=auth, json=body(pid, "A.mp4")).status_code == 400
    captured = []
    _asr(monkeypatch, lambda wav, language, keep: (captured.append(language) or [Word(language, 0, 300)], language))
    files = [
        _source(tmp_path, "new.mp4", "blue", "size=90x160:rate=30", "libx264", 550, "1.2").path.read_bytes(),
        _wav(),
    ]
    monkeypatch.setattr(
        jobs, "fetch_transport", httpx.MockTransport(lambda r: httpx.Response(200, content=files[int(r.url.path[1:])]))
    )
    # A user may edit the project after the worker was queued.
    with session_scope() as db:
        p = db.get_one(StudioProject, pid)
        p.edl = {"duration_ms": 370}
        p.transcript = {"words": [["new edit", 0, 370]]}
    assert execute(jid, get_settings(), None, True) == JobStatus.SUCCEEDED
    assert sorted(captured) == ["en", "fr"]
    assert execute(jid, get_settings(), None, True) == JobStatus.SUCCEEDED
    assert client.post(POST, headers=headers, json=req).json() == receipt
    detail = client.get(f"/v1/descript/projects/{pid}", headers=auth).json()
    assert detail["name"] == "Edited" and detail["folder_path"] == "Owned"
    assert set(detail["media_files"]) == {"Z original.wav", "A.mp4", "B #2.wav"}
    assert detail["compositions"] == [{"name": "Edited", "id": str(pid), "duration": 0.37, "media_type": "audio"}]
    job = client.get(f"/v1/descript/jobs/{jid}", headers=auth).json()
    assert "created_compositions" not in job["result"] and job["result"]["status"] == "success"
    assert set(job["result"]["media_status"]) == set(req["add_media"])
    assert client.get("/v1/descript/jobs", headers=auth, params={"project_id": str(pid)}).json()["data"][0] == job
    native = client.get(f"/v1/jobs/{jid}", headers=auth).json()
    assert "test-private" not in json.dumps(native) and "callback-private" not in json.dumps(native)
    for index, (name, uid) in enumerate(native["result"]["source_asset_ids"].items()):
        assert client.get(f"/v1/studio/projects/{pid}/sources/{uid}", headers=auth).json()["name"] == name
        assert client.get(f"/v1/studio/projects/{pid}/sources/{uid}", headers=foreign).status_code == 404
        assert source_path(get_settings().data_dir, tenant, UUID(uid)).read_bytes() == files[index]
        assert native["result"]["source_transcripts"][name]["words"] == [[req["add_media"][name]["language"], 0, 300]]
    with session_scope() as db:
        p = db.get_one(StudioProject, pid)
        assert (
            p.upload_id == original
            and p.duration_ms == 1000
            and p.edl == {"duration_ms": 370}
            and p.transcript == {"words": [["new edit", 0, 370]]}
        )
        entries = db.scalars(select(StudioUsage).where(StudioUsage.job_id == jid)).all()
        assert len(entries) == 1 and entries[0].kind == "media_minutes"
        assert entries[0].quantity == pytest.approx(native["result"]["media_ms"] / 60000)
    assert client.post(POST, headers=auth, json=body(pid, "A.mp4")).status_code == 400


def test_missing_collision_and_unready_projects_leave_no_jobs(client, project, monkeypatch):
    tenant, auth, pid, _ = project
    with session_scope() as db:
        p = StudioProject(tenant_id=tenant, name="Waiting")
        db.add(p)
        db.flush()
        unready = p.id
    for req, status in [
        (body(uuid4(), "x.wav"), 404),
        (body(unready, "x.wav"), 409),
        (body(pid, "Z original.wav"), 400),
        ({**body(pid, "x.wav"), "add_compositions": [{"clips": [{"media": "x.wav"}]}]}, 400),
        ({"project_id": str(pid), "add_media": {"x.wav": {"file_size": 22, "content_type": "audio/wav"}}}, 400),
    ]:
        assert client.post(POST, headers=auth, json=req).status_code == status
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(Job).where(Job.tenant_id == tenant)) == 0


def test_concurrent_name_reservations_release_on_cancel(client, project):
    _, auth, pid, _ = project
    req = body(pid, "same.wav")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: client.post(POST, headers=auth, json=req), range(2)))
    assert sorted(r.status_code for r in results) == [201, 400]
    win = next(r.json() for r in results if r.status_code == 201)
    assert client.delete("/v1/descript/jobs/" + win["job_id"], headers=auth).status_code == 204
    assert client.post(POST, headers=auth, json=req).status_code == 201


@needs_ffmpeg
def test_publish_failure_rolls_back_files_and_retries_once(client, project, monkeypatch):
    tenant, auth, pid, original = project
    req = body(pid, "a.wav", "b.wav")
    jid = UUID(client.post(POST, headers=auth, json=req).json()["job_id"])
    monkeypatch.setattr(jobs, "fetch_transport", httpx.MockTransport(lambda _: httpx.Response(200, content=_wav())))
    _asr(monkeypatch, lambda *a: ([Word("hello", 0, 100)], "en"))
    against = comp_import.os.link
    n = 0

    def interrupted(src, dest):
        nonlocal n
        n += 1
        if n == 2:
            raise OSError("Simulated disk interruption")
        return against(src, dest)

    with monkeypatch.context() as patch:
        patch.setattr(comp_import.os, "link", interrupted)
        with pytest.raises(RetryableJobError):
            execute(jid, get_settings(), None, False)
    with session_scope() as db:
        spec = db.get_one(Job, jid).options["_composition"]
        for item in spec["inputs"].values():
            assert not source_path(get_settings().data_dir, tenant, UUID(item["id"])).exists()
        assert (
            db.scalar(
                select(func.count()).select_from(StudioProjectSource).where(StudioProjectSource.project_id == pid)
            )
            == 0
        )
        assert db.scalar(select(func.count()).select_from(StudioUsage).where(StudioUsage.job_id == jid)) == 0
        assert db.get_one(StudioProject, pid).upload_id == original
    assert execute(jid, get_settings(), None, True) == JobStatus.SUCCEEDED
    with session_scope() as db:
        assert (
            db.scalar(
                select(func.count()).select_from(StudioProjectSource).where(StudioProjectSource.project_id == pid)
            )
            == 3
        )
        assert db.scalar(select(func.count()).select_from(StudioUsage).where(StudioUsage.job_id == jid)) == 1


@needs_ffmpeg
@pytest.mark.parametrize("case", ["invalid", "storage-limit", "project-deleted"])
def test_unpublished_batch_has_no_new_files_or_charges(client, project, monkeypatch, case):
    from dataclasses import replace

    tenant, auth, pid, original = project
    req = body(pid, "x.wav", "y.wav")
    jid = UUID(client.post(POST, headers=auth, json=req).json()["job_id"])
    _asr(monkeypatch, lambda *args: ([Word("one", 0, 100)], "en"))
    monkeypatch.setattr(
        jobs,
        "fetch_transport",
        httpx.MockTransport(
            lambda r: httpx.Response(
                200, content=(b"invalid fixture" if case == "invalid" and r.url.path == "/1" else _wav())
            )
        ),
    )
    if case == "storage-limit":
        from video_studio.usage import plan_for

        monkeypatch.setattr(
            comp_import, "plan_for", lambda tenant: replace(plan_for(tenant), max_upload_storage_bytes=1)
        )
    if case == "project-deleted":
        assert client.delete(f"/v1/studio/projects/{pid}", headers=auth).is_success
    assert execute(jid, get_settings(), None, True) == JobStatus.FAILED
    with session_scope() as db:
        job = db.get_one(Job, jid)
        for item in job.options["_composition"]["inputs"].values():
            assert not source_path(get_settings().data_dir, tenant, UUID(item["id"])).exists()
        assert db.scalar(select(func.count()).select_from(Upload).where(Upload.tenant_id == tenant)) == 1
        assert (
            db.scalar(
                select(func.count()).select_from(StudioProjectSource).where(StudioProjectSource.project_id == pid)
            )
            == 0
        )
        assert db.scalar(select(func.count()).select_from(StudioUsage).where(StudioUsage.job_id == jid)) == 0
        assert db.get_one(StudioProject, pid).upload_id == original


@needs_ffmpeg
def test_assembled_master_remains_private_and_silent_original_adds_no_words(client, make_tenant, monkeypatch, tmp_path):
    tenant, auth = make_tenant()
    monkeypatch.setattr(worker, "enqueue", lambda *_: None)
    monkeypatch.setattr(netguard, "public_addresses", lambda *_: ["93.184.216.34"])
    clips = {
        name: _source(tmp_path, name, color, "size=90x160:rate=30", "libx264", tone, "1.0").path.read_bytes()
        for name, color, tone in [("first.mp4", "red", 440), ("extra.mp4", "blue", None)]
    }
    monkeypatch.setattr(
        jobs, "fetch_transport", httpx.MockTransport(lambda r: httpx.Response(200, content=clips[r.url.path[1:]]))
    )
    monkeypatch.setattr(
        jobs, "make_transcriber", lambda *_: pytest.fail("unexpected speech recognition for silent media")
    )
    seed = {
        "add_media": {"first.mp4": {"url": "https://fixture.test/first.mp4"}},
        "add_compositions": [
            {"name": "Portrait", "width": 90, "height": 160, "clips": [{"media": "first.mp4", "mute": True}]}
        ],
    }
    received = client.post(POST, headers=auth, json=seed).json()
    pid = UUID(received["project_id"])
    assert execute(UUID(received["job_id"]), get_settings(), None, True) == JobStatus.SUCCEEDED
    with session_scope() as db:
        master = db.get_one(StudioProject, pid).upload_id
    req = {"project_id": str(pid), "add_media": {"extra.mp4": {"url": "https://fixture.test/extra.mp4"}}}
    accepted = client.post(POST, headers=auth, json=req)
    assert accepted.status_code == 201
    added = UUID(accepted.json()["job_id"])
    assert execute(added, get_settings(), None, True) == JobStatus.SUCCEEDED
    doc = client.get(f"/v1/descript/projects/{pid}", headers=auth).json()
    assert set(doc["media_files"]) == {"first.mp4", "extra.mp4"}
    assert doc["compositions"] == [{"id": str(pid), "name": "Portrait", "media_type": "video", "duration": 1}]
    assert client.get(f"/v1/studio/projects/{pid}/sources/{master}", headers=auth).status_code == 404
    with session_scope() as db:
        assert db.get_one(StudioProject, pid).upload_id == master
        native = db.get_one(Job, added).result
        assert native["source_transcripts"]["extra.mp4"]["words"] == []
        assert db.get_one(Upload, UUID(native["source_asset_ids"]["extra.mp4"])).has_audio is False
