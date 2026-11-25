"""Native Studio must not process bytes different from the completed upload receipt."""

import hashlib
import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from video_studio import objectstore
from video_studio.db import UploadStatus
from video_studio.render import RenderError
from video_studio.studio import sources

ORIGINAL = b"verified recording bytes"
REPLACEMENT = b"replaced recording bytes"


@pytest.fixture
def media(tmp_path, monkeypatch):
    project = SimpleNamespace(tenant_id=uuid.uuid4(), upload_id=uuid.uuid4(), source_job_id=None)
    upload = SimpleNamespace(
        tenant_id=project.tenant_id,
        status=UploadStatus.READY,
        container="mov",
        sha256=hashlib.sha256(ORIGINAL).hexdigest(),
        size_bytes=len(ORIGINAL),
    )
    settings = SimpleNamespace(data_dir=tmp_path, storage_backend="local")
    path = sources.source_path(tmp_path, project.tenant_id, project.upload_id)
    path.parent.mkdir(parents=True)
    path.write_bytes(ORIGINAL)
    probed = []
    downloads = []

    @contextmanager
    def session():
        yield SimpleNamespace(get=lambda model, id_: upload)

    def probe(path, container):
        probed.append(path.read_bytes())
        return sources.Source(path, container, True, True, 1000, 1080, 1920, 30.0)

    def download(key, dest):
        downloads.append(key)
        dest.write_bytes(ORIGINAL)

    store = SimpleNamespace(get_file=download)
    monkeypatch.setattr(sources, "session_scope", session)
    monkeypatch.setattr(sources, "probe", probe)
    monkeypatch.setattr(objectstore, "from_settings", lambda settings: store)
    return SimpleNamespace(
        project=project, upload=upload, settings=settings, path=path, probed=probed, downloads=downloads, store=store
    )


def test_valid_cached_source_needs_no_download(media):
    media.settings.storage_backend = "s3"
    result = sources.locate(media.settings, media.project)
    assert result.sha256 == media.upload.sha256
    assert media.probed == [ORIGINAL]
    assert media.downloads == []


@pytest.mark.parametrize("bad", [b"short", REPLACEMENT])
def test_corrupt_local_source_is_never_probed(media, bad):
    media.path.write_bytes(bad)
    with pytest.raises(RenderError, match="integrity verification"):
        sources.locate(media.settings, media.project)
    assert media.probed == []
    assert media.path.read_bytes() == bad


def test_missing_local_source_keeps_existing_error(media):
    media.path.unlink()
    with pytest.raises(RenderError, match="media file is missing"):
        sources.locate(media.settings, media.project)
    assert media.probed == []


def test_same_length_corrupt_cache_is_recovered_from_s3(media):
    assert len(REPLACEMENT) == len(ORIGINAL)
    media.path.write_bytes(REPLACEMENT)
    media.settings.storage_backend = "s3"
    result = sources.locate(media.settings, media.project)
    assert result.path == media.path
    assert media.path.read_bytes() == ORIGINAL
    assert media.probed == [ORIGINAL]
    assert media.downloads == [objectstore.upload_key(media.project.tenant_id, media.project.upload_id)]
    assert list(media.path.parent.iterdir()) == [media.path]


def test_missing_cache_is_recovered_from_s3(media):
    media.path.unlink()
    media.settings.storage_backend = "s3"
    sources.locate(media.settings, media.project)
    assert media.path.read_bytes() == ORIGINAL
    assert media.probed == [ORIGINAL]
    assert len(media.downloads) == 1


@pytest.mark.parametrize("cached", [False, True])
def test_corrupt_s3_bytes_are_not_promoted_or_probed(media, cached):
    media.settings.storage_backend = "s3"
    if cached:
        media.path.write_bytes(b"old partial cache")
    else:
        media.path.unlink()
    media.store.get_file = lambda key, dest: dest.write_bytes(REPLACEMENT)
    with pytest.raises(RenderError, match="integrity verification"):
        sources.locate(media.settings, media.project)
    assert media.probed == []
    if cached:
        assert media.path.read_bytes() == b"old partial cache"
    else:
        assert not media.path.exists()
    assert not list(media.path.parent.glob(".vs-source-*"))


def test_interrupted_download_is_cleaned_without_probe(media):
    media.settings.storage_backend = "s3"
    media.path.unlink()

    def interrupted(key, dest):
        dest.write_bytes(b"partial")
        raise OSError("interrupted")

    media.store.get_file = interrupted
    with pytest.raises(RenderError, match="could not read or restore"):
        sources.locate(media.settings, media.project)
    assert media.probed == []
    assert not media.path.exists()
    assert not list(media.path.parent.glob(".vs-source-*"))


def test_legacy_receipt_without_digest_still_checks_size(media):
    media.upload.sha256 = None
    assert sources.locate(media.settings, media.project).sha256 is None
    media.path.write_bytes(b"short")
    with pytest.raises(RenderError, match="integrity verification"):
        sources.locate(media.settings, media.project)
    assert media.probed == [ORIGINAL]


def test_foreign_upload_is_not_read_or_fetched(media):
    media.upload.tenant_id = uuid.uuid4()
    media.settings.storage_backend = "s3"
    with pytest.raises(RenderError, match="no longer available"):
        sources.locate(media.settings, media.project)
    assert media.probed == []
    assert media.downloads == []
