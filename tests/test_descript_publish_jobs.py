"""Official asynchronous private publication through HTTP and the native rendering worker."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from tests.test_descript_publish import META
from tests.test_studio_api import project_from
from tests.upload_fixtures import make_video, needs_ffmpeg
from video_studio import worker
from video_studio.config import get_settings
from video_studio.db import Job, JobStatus, StudioProject, StudioUsage, session_scope
from video_studio.jobs import execute
from video_studio.ratelimit import tier_for

POST = "/v1/descript/jobs/publish"
JOBS = "/v1/descript/jobs"


@pytest.fixture
def media_project(client, make_tenant, tmp_path):
    drive, headers = make_tenant("Private editor")
    pid = project_from(client, headers, make_video(tmp_path / "cut.mp4", 2.0, "320x180").read_bytes(), "Interview")[
        "id"
    ]
    with session_scope() as db:
        db.get_one(StudioProject, UUID(pid)).transcript = {"language": "en", "words": [["Original.", 100, 800]]}
    return drive, headers, pid


@needs_ffmpeg
def test_async_publish_real_artifacts_frozen_inputs_audio_selection_and_visibility(
    client, media_project, make_tenant, monkeypatch
):
    drive, headers, pid = media_project
    _, stranger = make_tenant()
    request = {"project_id": pid, "composition_id": pid[:5], "resolution": "480p"}
    key = {**headers, "Idempotency-Key": "same-publication"}
    monkeypatch.setattr(worker, "enqueue", lambda _: None)
    assert tier_for("POST", POST) == "studio"
    assert client.post(POST, headers={**headers, "Idempotency-Key": ""}, json=request).status_code == 400
    assert client.post(POST, headers=stranger, json=request).status_code == 404
    res = client.post(POST, headers=key, json=request)
    assert res.status_code == 201, res.text
    receipt = res.json()
    jid = UUID(receipt["job_id"])
    assert receipt["drive_id"] == drive and receipt["project_id"] == pid
    status_path = f"{JOBS}/{jid}"
    assert client.get(status_path, headers=headers).json()["job_state"] == "queued"
    assert client.get(status_path, headers=stranger).status_code == 404
    assert [r["job_id"] for r in client.get(JOBS, headers=headers, params={"job_type": "publish"}).json()["data"]] == [
        str(jid)
    ]
    with session_scope() as db:
        db.get_one(StudioProject, UUID(pid)).transcript = {"language": "en", "words": [["Changed.", 100, 1100]]}
    assert client.post(POST, headers=key, json=request).json() == receipt
    assert client.post(POST, headers=key, json={**request, "resolution": "720p"}).status_code == 409
    assert execute(jid, get_settings(), None, True) == JobStatus.SUCCEEDED
    assert execute(jid, get_settings(), None, True) == JobStatus.SUCCEEDED
    complete = client.get(status_path, headers=headers).json()
    assert complete["job_type"] == "publish" and complete["job_state"] == "stopped"
    result = complete["result"]
    assert result["status"] == "success" and result["media_type"] == "Video"
    metadata = client.get(META + result["share_url"].rsplit("/", 1)[1], headers=headers).json()
    assert "Original." in metadata["subtitles"] and "Changed." not in metadata["subtitles"]
    assert client.get(result["download_url"], headers=headers).content[4:8] == b"ftyp"
    links = client.get(f"/v1/jobs/{jid}/files", headers=headers).json()
    assert set(links["files"]) == {"output.mp4", "transcript.vtt"} and links["expires_in"] <= 900
    for url in links["files"].values():
        assert client.get(url).status_code == 401
        assert client.get(url, headers=stranger).status_code == 404
        assert client.get(url, headers=headers).status_code == 200
    with session_scope() as db:
        facts = db.get_one(Job, jid).result
        assert facts["height"] == 480 and facts["width"] == 854
        assert db.scalar(select(func.count()).select_from(StudioUsage).where(StudioUsage.job_id == jid)) == 2
    audio = client.post(POST, headers=headers, json={"project_id": pid, "media_type": "Audio"}).json()
    aj = UUID(audio["job_id"])
    assert execute(aj, get_settings(), None, True) == JobStatus.SUCCEEDED
    audio_res = client.get(f"{JOBS}/{aj}", headers=headers).json()["result"]
    assert audio_res["media_type"] == "Audio" and audio_res["share_url"] != result["share_url"]
    download = client.get(audio_res["download_url"], headers=headers)
    assert download.headers["content-type"].startswith("audio/mp4") and download.content[4:8] == b"ftyp"
    detail_path = f"/v1/descript/projects/{pid}"
    entries = client.get(detail_path, headers=headers).json()["publishes"]
    assert {entry["media_type"]: entry["share_url"] for entry in entries} == {
        "video": result["share_url"],
        "audio": audio_res["share_url"],
    }
    assert all(entry["composition_id"] == pid and entry["access_level"] == "private" for entry in entries)
    assert client.get(detail_path, headers=stranger).status_code == 404


@needs_ffmpeg
def test_publish_admission_cancellation_and_explicit_format_limits(client, media_project, make_tenant, monkeypatch):
    _, headers, pid = media_project
    monkeypatch.setattr(worker, "enqueue", lambda _: None)
    for options, expected in [
        ({"access_level": "drive"}, 403),
        ({"callback_url": "https://example.com/hook#fragment"}, 400),
        ({"media_type": "Audio", "resolution": "480p"}, 422),
        ({"resolution": "4K"}, 422),
        ({"resolution": "1440p"}, 422),
        ({"composition_id": str(uuid4())}, 404),
    ]:
        assert client.post(POST, headers=headers, json={"project_id": pid, **options}).status_code == expected
    from tests.test_descript_import import _wav
    from video_studio.db import Tenant

    with session_scope() as db:
        tid = UUID(media_project[0])
        db.get_one(Tenant, tid).plan = "free"
        running = Job(tenant_id=tid, topic="Already running", kind="studio_render", status=JobStatus.RUNNING)
        db.add(running)
        db.flush()
        running_id = running.id
    denied = client.post(POST, headers=headers, json={"project_id": pid})
    assert denied.status_code == 429 and denied.headers["Retry-After"] == "30"
    other_id, other = make_tenant("Other free workspace", plan="free")
    wav = client.post("/v1/studio/media", headers=other, files={"file": ("Take.wav", _wav(), "audio/wav")})
    assert wav.status_code == 201, wav.text
    aid = wav.json()["id"]
    assert client.post(POST, headers=other, json={"project_id": aid, "media_type": "Video"}).status_code == 422
    accepted = client.post(POST, headers=other, json={"project_id": aid})
    assert accepted.status_code == 201
    assert execute(UUID(accepted.json()["job_id"]), get_settings(), None, True) == JobStatus.SUCCEEDED
    outcome = client.get(f"{JOBS}/{accepted.json()['job_id']}", headers=other).json()
    assert outcome["result"]["media_type"] == "Audio"
    with session_scope() as db:
        db.get_one(Job, running_id).status = JobStatus.CANCELLED
    jid = client.post(POST, headers=headers, json={"project_id": pid}).json()["job_id"]
    assert client.delete(f"{JOBS}/{jid}", headers=headers).status_code == 204
    assert execute(UUID(jid), get_settings(), None, True) == JobStatus.CANCELLED
    assert client.get(f"{JOBS}/{jid}", headers=headers).json()["job_state"] == "cancelled"


@needs_ffmpeg
def test_late_older_render_keeps_its_own_revision_without_replacing_the_share_page(client, media_project, monkeypatch):
    _, auth, pid = media_project
    monkeypatch.setattr(worker, "enqueue", lambda _: None)
    first = UUID(client.post(POST, headers=auth, json={"project_id": pid}).json()["job_id"])
    with session_scope() as db:
        p = db.get_one(StudioProject, UUID(pid))
        p.name = "Final interview"
        p.transcript = {"words": [["Latest.", 0, 600]], "language": "en"}
    latest = UUID(client.post(POST, headers=auth, json={"project_id": pid}).json()["job_id"])
    for jid in (latest, first):
        assert execute(jid, get_settings(), None, True) == JobStatus.SUCCEEDED
    old = client.get(f"{JOBS}/{first}", headers=auth).json()["result"]
    new = client.get(f"{JOBS}/{latest}", headers=auth).json()["result"]
    assert old["share_url"] == new["share_url"] and old["download_url"] != new["download_url"]
    meta = client.get(META + new["share_url"].rsplit("/", 1)[1], headers=auth).json()
    assert meta["metadata"]["title"] == "Final interview" and "Latest." in meta["subtitles"]
    assert "Original." in client.get(old["download_url"] + "?captions=1", headers=auth).text


@needs_ffmpeg
def test_public_and_unlisted_share_tickets_check_live_visibility_and_revision(
    client, media_project, make_tenant, monkeypatch
):
    _, owner, pid = media_project
    _, foreign = make_tenant()
    monkeypatch.setattr(worker, "enqueue", lambda _: None)

    def queue(level):
        resp = client.post(POST, headers=owner, json={"project_id": pid, "access_level": level})
        assert resp.status_code == 201, resp.text
        return UUID(resp.json()["job_id"])

    def finish(jid):
        assert execute(jid, get_settings(), None, True) == JobStatus.SUCCEEDED
        return client.get(f"{JOBS}/{jid}", headers=owner).json()["result"]

    first = queue("unlisted")
    unlisted = finish(first)
    slug = unlisted["share_url"].rsplit("/", 1)[1]
    view_url = f"/v1/studio/shared/{slug}"
    view = client.get(view_url)
    assert view.status_code == 200 and "noindex" in view.headers["X-Robots-Tag"]
    assert set(view.json()) == {"title", "publish_type", "privacy", "duration_formatted", "download_url"}
    assert view.json()["privacy"] == "unlisted"
    url = unlisted["download_url"]
    part = client.get(url, headers={"Range": "bytes=0-31"})
    assert part.status_code == 206 and part.content[4:8] == b"ftyp"
    assert "no-store" in part.headers["Cache-Control"]
    assert "Original." in client.get(url + "?captions=1").text
    assert client.get(META + slug).status_code == 401
    assert client.get(META + slug, headers=foreign).json()["privacy"] == "unlisted"
    assert client.get(f"{JOBS}/{first}", headers=foreign).status_code == 404
    ticket = url.rsplit("/", 1)[1]
    assert client.get("/v1/media/" + ticket).status_code == 403
    assert client.get(f"/v1/studio/published/{slug}/media/{ticket}", headers=owner).status_code == 403
    assert client.get(f"/v1/studio/shared/{uuid4().hex}/media/{ticket}").status_code == 404
    assert client.get(url.rsplit(".", 1)[0] + ".wrong").status_code == 403

    second = queue("public")
    shared = finish(second)
    assert shared["share_url"] == unlisted["share_url"]
    assert client.get(view_url).json()["privacy"] == "public"
    assert client.get(url).status_code == 403
    assert client.get(shared["download_url"]).status_code == 200
    from video_studio import storage
    from video_studio.db import utcnow

    with monkeypatch.context() as future:
        future.setattr(storage.time, "time", lambda: utcnow().timestamp() + 901)
        assert client.get(shared["download_url"]).status_code == 403

    private = finish(queue("private"))
    assert private["share_url"] == shared["share_url"]
    for target in (view_url, shared["download_url"], shared["download_url"] + "?captions=1"):
        assert client.get(target).status_code == 404
    assert client.get(META + slug, headers=foreign).status_code == 404
    assert client.get(private["download_url"]).status_code == 401
    assert client.get(private["download_url"], headers=owner).status_code == 200

    current = queue("public")
    reopened = finish(current)
    assert reopened["share_url"] == shared["share_url"] and client.get(shared["download_url"]).status_code == 403
    scheduled = queue("public")
    withdraw = f"/v1/studio/projects/{pid}/private-publications"
    assert client.post(withdraw, headers=foreign, json={"render_job_id": str(current)}).status_code == 404
    assert client.post(withdraw, headers=owner, json={"render_job_id": str(current)}).status_code == 201
    assert client.get(reopened["download_url"]).status_code == 404
    assert execute(scheduled, get_settings(), None, False) == JobStatus.CANCELLED
    assert client.get(view_url).status_code == 404
    final = finish(queue("unlisted"))
    assert client.get(final["download_url"]).status_code == 200
    assert client.get(reopened["download_url"]).status_code == 403
    with session_scope() as db:
        db.get_one(StudioProject, UUID(pid)).deleted_at = utcnow()
    assert client.get(final["download_url"]).status_code == 404
    assert client.get(view_url).status_code == 404
