"""HTTP API, tenant isolation, quota, and worker execution tests for `/v1/motion/*`."""

from __future__ import annotations

import uuid
from dataclasses import replace

import pytest

from tests.test_motion_beats import _make_color_clip, _write_click_track
from video_studio.config import get_settings
from video_studio.db import Upload, UploadStatus, session_scope
from video_studio.ingest import source_path
from video_studio.jobs import execute
from video_studio.motion.engines.beats import probe_media
from video_studio.quotas import PLANS


def _store_ready_upload(tenant_id: str, filename: str, src_path) -> str:
    uid = uuid.uuid4()
    tid = uuid.UUID(tenant_id)
    dest = source_path(get_settings().data_dir, tid, uid)
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = src_path.read_bytes()
    dest.write_bytes(data)
    with session_scope() as db:
        db.add(
            Upload(
                id=uid,
                tenant_id=tid,
                filename=filename,
                size_bytes=len(data),
                received_bytes=len(data),
                status=UploadStatus.READY,
                container=src_path.suffix.lstrip("."),
                duration_ms=6000,
                sha256="0" * 64,
            )
        )
    return str(uid)


@pytest.mark.db
def test_motion_api_discovery_validation_and_auth(client, make_tenant):
    assert client.get("/v1/motion/engines").status_code == 401
    assert client.get("/v1/motion/engines/beats/templates").status_code == 401
    assert client.post("/v1/motion/validate", json={"engine": "beats", "spec": {}}).status_code == 401
    assert client.post("/v1/motion/renders", json={"engine": "beats", "spec": {}}).status_code == 401

    _, headers = make_tenant("motion-disc")
    engines = client.get("/v1/motion/engines", headers=headers)
    assert engines.status_code == 200
    rows = engines.json()
    assert any(r["name"] == "beats" and r["license"] == "ISC" for r in rows)

    tpls = client.get("/v1/motion/engines/beats/templates", headers=headers)
    assert tpls.status_code == 200
    assert {t["id"] for t in tpls.json()} == {"beat_cut", "beat_pulse_captions"}
    assert client.get("/v1/motion/engines/nope/templates", headers=headers).status_code == 404

    ok = client.post(
        "/v1/motion/validate",
        json={"engine": "beats", "spec": {"template": "beat_cut", "audio": "upload:1", "clips": ["upload:2"]}},
        headers=headers,
    )
    assert ok.status_code == 200 and ok.json() == {"valid": True, "engine": "beats", "errors": []}

    bad = client.post(
        "/v1/motion/validate",
        json={"engine": "beats", "spec": {"template": "beat_cut", "audio": "", "clips": []}},
        headers=headers,
    )
    assert bad.status_code == 200
    assert bad.json()["valid"] is False
    assert {e["path"] for e in bad.json()["errors"]} >= {"/audio", "/clips"}
    assert client.post("/v1/motion/validate", json={"engine": "nope", "spec": {}}, headers=headers).status_code == 404


@pytest.mark.db
def test_motion_beats_analyze_endpoint(client, make_tenant, tmp_path):
    _, headers = make_tenant("motion-analyze")
    wav = _write_click_track(tmp_path / "click.wav", duration_s=4.0, bpm=120.0)
    with wav.open("rb") as f:
        resp = client.post(
            "/v1/motion/beats/analyze",
            files={"file": ("click.wav", f, "audio/wav")},
            headers=headers,
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert 3.9 <= body["duration_s"] <= 4.1
    assert 105.0 <= body["tempo_bpm"] <= 135.0
    assert body["beat_count"] >= 5

    empty = client.post(
        "/v1/motion/beats/analyze",
        files={"file": ("empty.wav", b"", "audio/wav")},
        headers=headers,
    )
    assert empty.status_code == 422


@pytest.mark.db
@pytest.mark.render
def test_motion_render_tenant_isolation_quota_and_worker_execution(client, make_tenant, tmp_path, monkeypatch):
    dispatched = []
    monkeypatch.setattr("video_studio.worker.enqueue", dispatched.append)
    monkeypatch.setitem(PLANS, "business", replace(PLANS["business"], monthly_render_seconds=12))

    owner_id, owner = make_tenant("motion-owner")
    _, other = make_tenant("motion-other")

    click_wav = _write_click_track(tmp_path / "click.wav", duration_s=3.0, bpm=120.0)
    clip_a = _make_color_clip(tmp_path / "a.mp4", "0xff0000", duration_s=2.0)
    clip_b = _make_color_clip(tmp_path / "b.mp4", "0x00ff00", duration_s=2.0)

    audio_uid = _store_ready_upload(owner_id, "click.wav", click_wav)
    clip_a_uid = _store_ready_upload(owner_id, "a.mp4", clip_a)
    clip_b_uid = _store_ready_upload(owner_id, "b.mp4", clip_b)

    # Raw local path is refused for security.
    raw_path = client.post(
        "/v1/motion/renders",
        json={"engine": "beats", "spec": {"template": "beat_cut", "audio": str(click_wav), "clips": [str(clip_a)]}},
        headers=owner,
    )
    assert raw_path.status_code == 422

    body = {
        "engine": "beats",
        "spec": {
            "template": "beat_cut",
            "audio": f"upload:{audio_uid}",
            "clips": [f"upload:{clip_a_uid}", f"upload:{clip_b_uid}"],
            "cut_every_n_beats": 2,
            "width": 1080,
            "height": 1920,
            "fps": 30,
            "duration_s": 3.0,
        },
    }

    # Another tenant cannot reference owner's uploads.
    assert client.post("/v1/motion/renders", json=body, headers=other).status_code == 404

    # Queue with Idempotency-Key and verify replay + conflict.
    first = client.post("/v1/motion/renders", json=body, headers={**owner, "Idempotency-Key": "motion-k1"})
    assert first.status_code == 202, first.text
    job_id = first.json()["id"]
    assert dispatched == [uuid.UUID(job_id)]

    replay = client.post("/v1/motion/renders", json=body, headers={**owner, "Idempotency-Key": "motion-k1"})
    assert replay.status_code == 202 and replay.json()["id"] == job_id

    conflict_body = {"engine": "beats", "spec": {**body["spec"], "cut_every_n_beats": 4}}
    conflict = client.post("/v1/motion/renders", json=conflict_body, headers={**owner, "Idempotency-Key": "motion-k1"})
    assert conflict.status_code == 409

    # Execute on the real worker and download the finished MP4.
    status = execute(uuid.UUID(job_id), get_settings(), None, True)
    assert status.value == "succeeded"

    job = client.get(f"/v1/jobs/{job_id}", headers=owner).json()
    assert job["status"] == "succeeded"
    assert job["result"]["width"] == 1080
    assert job["result"]["height"] == 1920

    assert client.get(f"/v1/jobs/{job_id}/files", headers=other).status_code == 404
    links = client.get(f"/v1/jobs/{job_id}/files", headers=owner).json()["files"]
    assert "output.mp4" in links

    mp4_resp = client.get(links["output.mp4"])
    assert mp4_resp.status_code == 200
    downloaded = tmp_path / "downloaded.mp4"
    downloaded.write_bytes(mp4_resp.content)
    facts = probe_media(downloaded)
    assert facts["has_video"] and facts["has_audio"]
    assert (facts["width"], facts["height"]) == (1080, 1920)
    assert 2.85 <= facts["duration_s"] <= 3.15
