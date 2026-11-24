import uuid
from types import SimpleNamespace

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

from video_studio.clip_downloads import (
    ClipManifestError,
    ClipStorageUnavailable,
    clip_bundle_names,
    clip_download_links,
)
from video_studio.objectstore import S3ObjectStore, object_key
from video_studio.storage import job_dir, verify


class FakeStore:
    def __init__(self, objects):
        self.objects = set(objects)
        self.sizes = {}
        self.checked = []
        self.signed = []

    def exists(self, key):
        self.checked.append(key)
        return key in self.objects

    def object_size(self, key):
        self.checked.append(key)
        return self.sizes.get(key, 7) if key in self.objects else None

    def presigned_get(self, key, ttl_s, filename):
        self.signed.append((key, ttl_s, filename))
        return f"https://storage.example/{key}?signature={len(self.signed)}"


@pytest.fixture
def bundle(tmp_path):
    tenant, job = uuid.uuid4(), uuid.uuid4()
    settings = SimpleNamespace(
        storage_backend="s3",
        data_dir=tmp_path,
        signed_url_ttl_s=300,
        public_base_url="http://testserver",
        signing_secret="test-secret",
    )
    result = {"kind": "studio_clips", "clips": [{"file": "clip-2.mp4"}, {"file": "clip-1.mp4"}]}
    names = ["clip-2.mp4", "clip-1.mp4", "clips.json"]
    return settings, tenant, job, result, names


def test_s3_bundle_does_not_require_worker_disk_and_refreshes_links(bundle, monkeypatch):
    settings, tenant, job, result, names = bundle
    keys = [object_key(tenant, job, name) for name in names]
    store = FakeStore([*keys, object_key(tenant, job, "clip-3.mp4")])
    monkeypatch.setattr("video_studio.objectstore.from_settings", lambda _: store)
    assert not job_dir(settings.data_dir, tenant, job).exists()
    first = clip_download_links(settings, tenant, job, result)
    second = clip_download_links(settings, tenant, job, result)
    assert list(first) == list(second) == names
    assert first != second
    assert store.checked == keys * 2
    assert store.signed == [(key, 300, name) for key, name in zip(keys, names, strict=True)] * 2


def test_missing_s3_object_cannot_fall_back_to_stale_local_file(bundle, monkeypatch):
    settings, tenant, job, result, names = bundle
    directory = job_dir(settings.data_dir, tenant, job)
    directory.mkdir(parents=True)
    for name in names:
        (directory / name).write_bytes(b"stale")
    store = FakeStore(object_key(tenant, job, name) for name in names if name != "clips.json")
    monkeypatch.setattr("video_studio.objectstore.from_settings", lambda _: store)
    with pytest.raises(ClipStorageUnavailable, match="clips.json"):
        clip_download_links(settings, tenant, job, result)
    assert not store.signed


def test_storage_provider_error_is_sanitized(bundle, monkeypatch):
    settings, tenant, job, result, _ = bundle

    def unavailable(_):
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "private provider detail"}}, "HeadObject")

    store = FakeStore([])
    monkeypatch.setattr(store, "object_size", unavailable)
    monkeypatch.setattr(store, "exists", unavailable)
    monkeypatch.setattr("video_studio.objectstore.from_settings", lambda _: store)
    with pytest.raises(ClipStorageUnavailable, match="^clip downloads are temporarily unavailable$"):
        clip_download_links(settings, tenant, job, result)
    assert not store.signed


def test_local_bundle_only_signs_declared_files(bundle):
    settings, tenant, job, result, names = bundle
    settings.storage_backend = "local"
    directory = job_dir(settings.data_dir, tenant, job)
    directory.mkdir(parents=True)
    for name in [*names, "clip-3.mp4", "output.mp4"]:
        (directory / name).write_bytes(b"fixture")
    links = clip_download_links(settings, tenant, job, result)
    assert list(links) == names
    for name, link in links.items():
        assert verify(settings.signing_secret, link.rsplit("/", 1)[1]) == (tenant, job, name)
    (directory / "clip-1.mp4").unlink()
    with pytest.raises(ClipStorageUnavailable, match="clip-1.mp4"):
        clip_download_links(settings, tenant, job, result)


def test_signed_local_download_requires_configured_secret(bundle):
    settings, tenant, job, result, names = bundle
    settings.storage_backend = "local"
    settings.signing_secret = ""
    directory = job_dir(settings.data_dir, tenant, job)
    directory.mkdir(parents=True)
    for name in names:
        (directory / name).write_bytes(b"fixture")
    with pytest.raises(ClipStorageUnavailable, match="^clip downloads are temporarily unavailable$"):
        clip_download_links(settings, tenant, job, result)


@pytest.mark.parametrize(
    "result",
    [
        None,
        {"kind": "video", "clips": [{"file": "clip-1.mp4"}]},
        {"kind": "studio_clips", "clips": []},
        {"kind": "studio_clips", "clips": [{"file": "../clip-1.mp4"}]},
        {"kind": "studio_clips", "clips": [{"file": "output.mp4"}]},
        {"kind": "studio_clips", "clips": [{"file": "clip-11.mp4"}]},
        {"kind": "studio_clips", "clips": [{"file": "clip-1.mp4"}] * 2},
        {"kind": "studio_clips", "clips": [{"file": "clip-1.mp4", "size_bytes": 3}]},
    ],
)
def test_invalid_manifest_is_rejected_before_storage(bundle, monkeypatch, result):
    settings, tenant, job, _, _ = bundle

    def unexpected(_):
        pytest.fail("invalid bundle must not contact storage")

    monkeypatch.setattr("video_studio.objectstore.from_settings", unexpected)
    with pytest.raises(ClipManifestError, match="invalid bundle manifest"):
        clip_download_links(settings, tenant, job, result)


def test_current_manifest_with_integrity_metadata():
    result = {
        "kind": "studio_clips",
        "clips": [{"file": "clip-1.mp4", "size_bytes": 100, "sha256": "a" * 64}],
    }
    assert clip_bundle_names(result) == ["clip-1.mp4", "clips.json"]


@pytest.mark.db
def test_clip_files_api_uses_s3_manifest_and_preserves_access_checks(client, make_tenant, monkeypatch):
    from video_studio.config import get_settings
    from video_studio.db import Job, JobStatus, session_scope, utcnow

    tenant, headers = make_tenant("clip-s3-owner")
    _, foreign_headers = make_tenant("clip-s3-foreign")
    tenant_id = uuid.UUID(tenant)
    with session_scope() as db:
        job = Job(
            tenant_id=tenant_id,
            kind="studio_clips",
            topic="bundle",
            status=JobStatus.SUCCEEDED,
            result={"kind": "studio_clips", "clips": [{"file": "clip-1.mp4"}]},
            finished_at=utcnow(),
        )
        db.add(job)
        db.flush()
        job_id = job.id
    settings = get_settings().model_copy(update={"storage_backend": "s3"})
    assert not job_dir(settings.data_dir, tenant_id, job_id).exists()
    keys = [object_key(tenant_id, job_id, name) for name in ("clip-1.mp4", "clips.json")]
    store = FakeStore(keys)
    monkeypatch.setattr("video_studio.api.get_settings", lambda: settings)
    monkeypatch.setattr("video_studio.objectstore.from_settings", lambda _: store)
    path = f"/v1/jobs/{job_id}/files"
    assert client.get(path, headers=foreign_headers).status_code == 404
    assert not store.checked
    response = client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    assert set(response.json()["files"]) == {"clip-1.mp4", "clips.json"}
    store.sizes[keys[0]] = 0
    response = client.get(path, headers=headers)
    assert response.status_code == 503 and "clip-1.mp4" in response.json()["detail"]
    store.sizes.clear()
    store.objects.remove(keys[1])
    response = client.get(path, headers=headers)
    assert response.status_code == 503 and "clips.json" in response.json()["detail"]
    with session_scope() as db:
        row = db.get(Job, job_id)
        row.result = {"kind": "studio_clips", "clips": []}
    assert client.get(path, headers=headers).status_code == 409
    with session_scope() as db:
        db.get(Job, job_id).purged_at = utcnow()
    assert client.get(path, headers=headers).status_code == 410


@pytest.mark.parametrize("backend", ["local", "s3"])
@pytest.mark.parametrize(
    ("name", "size", "modern"),
    [
        ("clip-1.mp4", 0, False),
        ("clips.json", 0, False),
        ("clip-1.mp4", 3, True),
        ("clip-2.mp4", 8, True),
    ],
)
def test_bundle_refuses_empty_or_wrong_sized_artifacts(bundle, monkeypatch, backend, name, size, modern):
    settings, tenant, job, result, names = bundle
    settings.storage_backend = backend
    if modern:
        for clip in result["clips"]:
            clip.update(size_bytes=7, sha256="a" * 64)
    store = FakeStore(object_key(tenant, job, item) for item in names)
    store.sizes[object_key(tenant, job, name)] = size
    monkeypatch.setattr("video_studio.objectstore.from_settings", lambda _: store)
    if backend == "local":
        directory = job_dir(settings.data_dir, tenant, job)
        directory.mkdir(parents=True)
        for item in names:
            (directory / item).write_bytes(b"x" * (size if item == name else 7))
    with pytest.raises(ClipStorageUnavailable, match=name):
        clip_download_links(settings, tenant, job, result)
    assert not store.signed


@pytest.mark.parametrize("backend", ["local", "s3"])
def test_bundle_accepts_matching_sizes(bundle, monkeypatch, backend):
    settings, tenant, job, result, names = bundle
    settings.storage_backend = backend
    for clip in result["clips"]:
        clip.update(size_bytes=7, sha256="a" * 64)
    store = FakeStore(object_key(tenant, job, name) for name in names)
    monkeypatch.setattr("video_studio.objectstore.from_settings", lambda _: store)
    if backend == "local":
        directory = job_dir(settings.data_dir, tenant, job)
        directory.mkdir(parents=True)
        for name in names:
            (directory / name).write_bytes(b"fixture")
    assert list(clip_download_links(settings, tenant, job, result)) == names


def test_s3_object_size_uses_single_head_and_distinguishes_missing_empty_and_denied():
    client = boto3.client(
        "s3", region_name="us-east-1", aws_access_key_id="testing", aws_secret_access_key="testing"
    )
    store = S3ObjectStore("test-bucket", client=client)
    params = {"Bucket": "test-bucket", "Key": "example"}
    with Stubber(client) as stub:
        stub.add_response("head_object", {"ContentLength": 123}, params)
        stub.add_response("head_object", {"ContentLength": 0}, params)
        stub.add_client_error("head_object", "404", expected_params=params)
        stub.add_client_error("head_object", "AccessDenied", expected_params=params)
        stub.add_response("head_object", {}, params)
        assert store.object_size("example") == 123
        assert store.object_size("example") == 0
        assert store.object_size("example") is None
        with pytest.raises(ClientError):
            store.object_size("example")
        with pytest.raises(ValueError, match="invalid object size"):
            store.object_size("example")
        stub.assert_no_pending_responses()
