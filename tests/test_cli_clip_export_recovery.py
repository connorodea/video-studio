"""Recovery of a completed, checksummed native export without another media transfer."""

import hashlib
import json

import pytest

from video_studio.cli_clip_workflow import _download_bundle
from video_studio.client import ClientError

WORKFLOW = "00000000-0000-4000-8000-000000000001"
PROJECT = "00000000-0000-4000-8000-000000000002"
JOB = "00000000-0000-4000-8000-000000000003"
MEDIA = b"fixture"


class FakeClient:
    def __init__(self, *, legacy=False):
        self.clips = [{"file": "clip-1.mp4", "start_ms": 1000}]
        if not legacy:
            self.clips[0].update(size_bytes=len(MEDIA), sha256=hashlib.sha256(MEDIA).hexdigest())
        self.files_calls = 0
        self.downloads = 0
        self.confirmations = 0
        self.fail_confirmation = False

    def studio(self, method, path, **kwargs):
        if method == "GET":
            assert path == f"/v1/studio/clip-workflows/{WORKFLOW}"
            return {"id": WORKFLOW, "project_id": PROJECT, "state": "succeeded", "clips_job_id": JOB}
        assert method == "POST" and path == f"/v1/jobs/{JOB}/clip-export-confirmation"
        assert kwargs == {"json": {"confirm_downloaded": True}}
        self.confirmations += 1
        if self.fail_confirmation:
            raise ClientError("receipt unavailable", status=503)
        return {"job_id": JOB, "download_confirmed_at": "2026-11-25T04:22:00Z"}

    def job(self, job_id):
        assert job_id == JOB
        return {
            "id": JOB,
            "kind": "studio_clips",
            "status": "succeeded",
            "result": {"kind": "studio_clips", "project_id": PROJECT, "clips": self.clips},
        }

    def files(self, job_id):
        assert job_id == JOB
        self.files_calls += 1
        return {name: f"https://storage.example.test/{name}" for name in ("clip-1.mp4", "clips.json")}

    def download(self, url, dest):
        self.downloads += 1
        assert url.endswith(dest.name)
        dest.write_bytes(json.dumps(self.clips).encode() if dest.name == "clips.json" else MEDIA)


def test_saved_bundle_resumes_after_confirmation_failure(tmp_path):
    client = FakeClient()
    output = tmp_path / "bundle"
    client.fail_confirmation = True
    first = _download_bundle(client, WORKFLOW, output)
    assert first["confirmation"] == "unknown"
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in output.iterdir()}
    client.fail_confirmation = False
    replay = _download_bundle(client, WORKFLOW, output)
    assert first["resumed"] is False
    assert replay["confirmation"] == "recorded"
    assert replay["resumed"] is True
    assert replay["integrity"] == "sha256-verified"
    assert client.files_calls == 1 and client.downloads == 2 and client.confirmations == 2
    assert before == {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in output.iterdir()}


@pytest.mark.parametrize("defect", ["missing", "corrupt", "manifest", "extra", "file-symlink", "legacy"])
def test_invalid_existing_bundle_is_not_confirmed_or_overwritten(tmp_path, defect):
    client = FakeClient(legacy=defect == "legacy")
    output = tmp_path / "bundle"
    output.mkdir()
    media = output / "clip-1.mp4"
    media.write_bytes(MEDIA)
    (output / "clips.json").write_text(json.dumps(client.clips))
    if defect == "missing":
        media.unlink()
    elif defect == "corrupt":
        media.write_bytes(b"corrupt")
    elif defect == "manifest":
        (output / "clips.json").write_text("[]")
    elif defect == "extra":
        (output / "unrelated.txt").write_text("keep me")
    elif defect == "file-symlink":
        target = tmp_path / "other.mp4"
        target.write_bytes(MEDIA)
        media.unlink()
        media.symlink_to(target)
    before = {p.name: p.read_bytes() for p in output.iterdir()}
    with pytest.raises(ClientError, match="output directory already exists"):
        _download_bundle(client, WORKFLOW, output)
    assert client.files_calls == client.downloads == client.confirmations == 0
    assert before == {p.name: p.read_bytes() for p in output.iterdir()}
    if defect == "file-symlink":
        assert media.is_symlink()


def test_destination_symlink_is_never_resumed(tmp_path):
    client = FakeClient()
    actual = tmp_path / "actual"
    actual.mkdir()
    (actual / "clip-1.mp4").write_bytes(MEDIA)
    (actual / "clips.json").write_text(json.dumps(client.clips))
    output = tmp_path / "bundle"
    output.symlink_to(actual, target_is_directory=True)
    with pytest.raises(ClientError, match="output directory already exists"):
        _download_bundle(client, WORKFLOW, output)
    assert client.files_calls == client.downloads == client.confirmations == 0
    assert output.is_symlink()
