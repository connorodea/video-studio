"""Real HTTP, PostgreSQL, worker and signed-file checks for saved design renders."""

import hashlib
import io
import uuid
from dataclasses import replace

import pytest
from kombu.exceptions import OperationalError
from PIL import Image
from sqlalchemy import func, select

from tests.test_creative_design import GREEN, MAGENTA
from tests.test_creative_element_api import ELEMENTS, manifest, upload
from tests.test_creative_motion_worker import _upload_tone
from video_studio.config import get_settings
from video_studio.db import Job, StudioUsage, session_scope
from video_studio.graphics.creative_design import CreativeDesign
from video_studio.ingest import uses_upload
from video_studio.jobs import RetryableJobError, execute
from video_studio.quotas import PLANS
from video_studio.render import probe
from video_studio.storage import job_dir, sign

RENDERS = "/v1/creative/renders"


def publish(client, headers, *, assets=None, portrait=False):
    design = manifest(assets=assets)
    if portrait:
        design["design"]["composition"].update(width=1080, height=1920)
        design["reference"] = CreativeDesign.model_validate(design["design"]).reference.model_dump(mode="json")
    response = client.post(ELEMENTS, json=design, headers=headers)
    assert response.status_code == 201, response.text
    return {key: design[key] for key in ("library_id", "reference")}


def submit(client, request, headers, key="render-once"):
    return client.post(RENDERS, json=request, headers={**headers, "Idempotency-Key": key})


def owned_job(client, url, owner):
    response = client.get(url, headers=owner)
    assert response.status_code == 200, response.text
    return response.json()


def charge_count(job_id):
    with session_scope() as db:
        return db.scalar(select(func.count()).select_from(StudioUsage).where(StudioUsage.job_id == uuid.UUID(job_id)))


@pytest.mark.db
def test_render_admission_and_reservation_release(client, make_tenant, monkeypatch):
    _, owner = make_tenant()
    _, other = make_tenant()
    monkeypatch.setitem(PLANS, "business", replace(PLANS["business"], monthly_render_seconds=2))
    dispatched = []
    monkeypatch.setattr("video_studio.worker.enqueue", dispatched.append)

    ref = publish(client, owner, portrait=True)
    body = ref | {"format": "mp4"}
    assert submit(client, body, {}).status_code == 401
    assert client.post(RENDERS, json=body, headers=owner).status_code == 422
    assert submit(client, body, other).status_code == 404
    assert submit(client, body | {"html": "<script></script>"}, owner).status_code == 422
    assert submit(client, body | {"frame": 0}, owner).status_code == 422
    assert submit(client, body | {"reference": ref["reference"] | {"sha256": "0" * 64}}, owner).status_code == 409

    response = submit(client, body, owner)
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    assert dispatched == [uuid.UUID(job_id)]
    assert submit(client, body, owner).json()["id"] == job_id
    assert submit(client, body | {"format": "png"}, owner).status_code == 409
    assert submit(client, body, owner, "render-two").status_code == 202
    denied = submit(client, body, owner, "render-three")
    assert denied.status_code == 429 and denied.headers["Retry-After"]
    assert client.get(f"/v1/jobs/{job_id}/files", headers=other).status_code == 404
    assert client.get(f"/v1/jobs/{job_id}/files", headers=owner).status_code == 409
    assert client.post(f"/v1/jobs/{job_id}/cancel", headers=owner).json()["status"] == "cancelled"
    assert submit(client, body, owner, "render-three").status_code == 202
    assert charge_count(job_id) == 0

    schema = client.get("/openapi.json").json()
    request = schema["components"]["schemas"]["CreativeRenderRequest"]
    assert request["additionalProperties"] is False
    assert "CreativeRenderDesignReference" in schema["components"]["schemas"]


@pytest.mark.db
@pytest.mark.render
@pytest.mark.parametrize(
    ("format", "file_name", "media_type"), [("png", "output.png", "image/png"), ("jpeg", "output.jpg", "image/jpeg")]
)
def test_real_signed_image_and_retry(client, make_tenant, chromium, monkeypatch, format, file_name, media_type):
    tenant, owner = make_tenant()
    _, other = make_tenant()
    green = upload(tenant, "green.png", GREEN)
    magenta = upload(tenant, "magenta.png", MAGENTA)
    ref = publish(client, owner, assets={"green": green, "magenta": magenta})

    def unavailable(_):
        raise OperationalError("broker acknowledgement lost")

    monkeypatch.setattr("video_studio.worker.enqueue", unavailable)
    response = submit(client, ref | {"format": format, "frame": 11}, owner)
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "queued"
    job_id = response.json()["id"]
    url = f"/v1/jobs/{job_id}"
    from video_studio import creative_render_job

    real_render = creative_render_job.render_scene

    def interrupted(*args, **kwargs):
        raise OSError("temporary filesystem failure")

    with monkeypatch.context() as patch:
        patch.setattr(creative_render_job, "render_scene", interrupted)
        with pytest.raises(RetryableJobError):
            execute(uuid.UUID(job_id), get_settings(), None, False)
    assert owned_job(client, url, owner)["status"] == "queued"
    assert charge_count(job_id) == 0
    assert creative_render_job.render_scene is real_render
    assert execute(uuid.UUID(job_id), get_settings(), None, True).value == "succeeded"
    assert execute(uuid.UUID(job_id), get_settings(), None, True).value == "succeeded"

    job = owned_job(client, url, owner)
    assert job["result"]["file"] == file_name
    assert job["result"]["duration_ms"] == 0
    links = owned_job(client, url + "/files", owner)["files"]
    assert list(links) == [file_name]
    assert client.get(url + "/files", headers=other).status_code == 404
    downloaded = client.get(links[file_name])
    assert downloaded.status_code == 200 and downloaded.headers["content-type"] == media_type
    assert hashlib.sha256(downloaded.content).hexdigest() == job["result"]["sha256"]
    with Image.open(io.BytesIO(downloaded.content)) as image:
        assert image.size == (64, 64)
        red, green_value, blue = image.convert("RGB").getpixel((44, 14))
        assert red > 200 and green_value < 60 and blue < 60
    assert charge_count(job_id) == 1

    expired = sign(get_settings().signing_secret, uuid.UUID(tenant), uuid.UUID(job_id), file_name, 1, now=0)
    assert client.get("/v1/media/" + expired).status_code == 403


@pytest.mark.db
@pytest.mark.render
def test_real_portrait_render_with_pinned_audio(client, make_tenant, data_dir, chromium, monkeypatch):
    tenant, owner = make_tenant()
    _, other = make_tenant()
    ref = publish(client, owner, portrait=True)
    other_ref = publish(client, other, portrait=True)
    with session_scope() as db:
        audio_id, digest = _upload_tone(db, data_dir, uuid.UUID(tenant), 440)

    cue = {"asset_id": audio_id, "asset_sha256": digest, "start_frame": 2, "end_frame": 10}
    body = ref | {"format": "mp4", "audio": [cue]}
    assert submit(client, other_ref | {"format": "mp4", "audio": [cue]}, other).status_code == 404
    assert submit(client, body | {"audio": [cue | {"end_frame": 13}]}, owner).status_code == 422
    monkeypatch.setattr("video_studio.worker.enqueue", lambda _: None)
    response = submit(client, body, owner)
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    with session_scope() as db:
        assert db.scalar(select(Job.id).where(uses_upload(uuid.UUID(audio_id)))) == uuid.UUID(job_id)
    assert client.delete(f"/v1/uploads/{audio_id}", headers=owner).status_code == 409
    assert execute(uuid.UUID(job_id), get_settings(), None, True).value == "succeeded"
    result = owned_job(client, f"/v1/jobs/{job_id}", owner)["result"]
    assert (result["width"], result["height"], result["duration_ms"]) == (1080, 1920, 1000)
    mp4 = job_dir(data_dir, uuid.UUID(tenant), uuid.UUID(job_id)) / "output.mp4"
    streams = probe(mp4)["streams"]
    assert [(stream["codec_type"], stream["codec_name"]) for stream in streams] == [("video", "h264"), ("audio", "aac")]
    assert int(streams[0]["nb_frames"]) == 12
    assert (streams[0]["width"], streams[0]["height"]) == (1080, 1920)
    files = owned_job(client, f"/v1/jobs/{job_id}/files", owner)["files"]
    assert hashlib.sha256(client.get(files["output.mp4"]).content).hexdigest() == result["sha256"]
    assert charge_count(job_id) == 1


@pytest.mark.db
def test_cancel_during_render_prevents_publication(client, make_tenant, monkeypatch):
    from video_studio import creative_render_job

    tenant, owner = make_tenant()
    ref = publish(client, owner)
    monkeypatch.setattr("video_studio.worker.enqueue", lambda _: None)
    response = submit(client, ref | {"format": "png"}, owner)
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    url = f"/v1/jobs/{job_id}"

    def finish_after_cancel(scene, path, **kwargs):
        image = Image.new("RGB", (scene.width, scene.height), "red")
        image.save(path)
        cancelled = client.post(url + "/cancel", headers=owner)
        assert cancelled.status_code == 200, cancelled.text

    monkeypatch.setattr(creative_render_job, "render_scene", finish_after_cancel)
    assert execute(uuid.UUID(job_id), get_settings(), None, True).value == "cancelled"
    assert owned_job(client, url, owner)["status"] == "cancelled"
    assert client.get(url + "/files", headers=owner).status_code == 409
    assert not (job_dir(get_settings().data_dir, uuid.UUID(tenant), uuid.UUID(job_id)) / "output.png").exists()
    assert charge_count(job_id) == 0


@pytest.mark.db
def test_removing_audio_during_admission_refuses_the_job(client, make_tenant, data_dir, monkeypatch):
    from video_studio import creative_render_api

    tenant, owner = make_tenant()
    ref = publish(client, owner, portrait=True)
    with session_scope() as db:
        audio_id, digest = _upload_tone(db, data_dir, uuid.UUID(tenant), 440)
    dispatched = []
    monkeypatch.setattr("video_studio.worker.enqueue", dispatched.append)
    validate = creative_render_api.validate_input

    def remove_after_preflight(db, tenant_id, request):
        inputs = validate(db, tenant_id, request)
        removed = client.delete(f"/v1/uploads/{audio_id}", headers=owner)
        assert removed.status_code == 200, removed.text
        return inputs

    monkeypatch.setattr(creative_render_api, "validate_input", remove_after_preflight)
    cue = {"asset_id": audio_id, "asset_sha256": digest, "end_frame": 8}
    assert submit(client, ref | {"format": "mp4", "audio": [cue]}, owner).status_code == 404
    assert dispatched == []
    with session_scope() as db:
        assert db.scalar(select(Job.id).where(Job.tenant_id == uuid.UUID(tenant))) is None
