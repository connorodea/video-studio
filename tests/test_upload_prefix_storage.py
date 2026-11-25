"""Persisted upload-prefix and completion consistency regressions."""

import uuid

import pytest

from video_studio.ingest import UploadStorageConflict, append_chunk, part_path, require_complete_part


def test_missing_prefix_does_not_create_sparse_file(tmp_path):
    path = tmp_path / "source.part"
    with pytest.raises(UploadStorageConflict, match="start again"):
        append_chunk(path, 5, b"world")
    assert not path.exists()


def test_short_prefix_is_unchanged(tmp_path):
    path = tmp_path / "source.part"
    path.write_bytes(b"abc")
    with pytest.raises(UploadStorageConflict, match="start again"):
        append_chunk(path, 5, b"world")
    assert path.read_bytes() == b"abc"


def test_first_chunk_and_committed_prefix_replay(tmp_path):
    path = tmp_path / "source.part"
    assert append_chunk(path, 0, b"hello") == 5
    assert append_chunk(path, 5, b" world") == 11
    assert append_chunk(path, 5, b"!") == 6
    assert path.read_bytes() == b"hello!"


@pytest.mark.parametrize("contents", [None, b"1234", b"123456"])
def test_complete_requires_exact_persisted_size(tmp_path, contents):
    path = tmp_path / "source.part"
    if contents is not None:
        path.write_bytes(contents)
    with pytest.raises(UploadStorageConflict, match="start again"):
        require_complete_part(path, 5)
    if contents is None:
        assert not path.exists()
    else:
        assert path.read_bytes() == contents


def test_complete_accepts_exact_size(tmp_path):
    path = tmp_path / "source.part"
    path.write_bytes(b"12345")
    require_complete_part(path, 5)


@pytest.mark.db
@pytest.mark.parametrize("contents", [None, b"abc"])
def test_chunk_refuses_lost_acknowledged_prefix(client, make_tenant, data_dir, contents):
    tenant_id, headers = make_tenant("lost-prefix")
    up = client.post("/v1/uploads", json={"filename": "a.mp4", "size_bytes": 10}, headers=headers).json()
    url = f"/v1/uploads/{up['id']}"
    assert client.patch(url, content=b"12345", headers={**headers, "Upload-Offset": "0"}).status_code == 200
    part = part_path(data_dir, uuid.UUID(str(tenant_id)), uuid.UUID(up["id"]))
    if contents is None:
        part.unlink()
    else:
        part.write_bytes(contents)
    result = client.patch(url, content=b"67890", headers={**headers, "Upload-Offset": "5"})
    assert result.status_code == 409 and "start again" in result.json()["detail"]
    assert "Upload-Offset" not in result.headers
    assert client.get(url, headers=headers).json()["received_bytes"] == 5
    if contents is None:
        assert not part.exists()
    else:
        assert part.read_bytes() == contents


@pytest.mark.db
@pytest.mark.parametrize("contents", [None, b"1234", b"123456"])
def test_completion_refuses_wrong_persisted_size(client, make_tenant, data_dir, contents):
    tenant_id, headers = make_tenant("lost-complete")
    up = client.post("/v1/uploads", json={"filename": "a.mp4", "size_bytes": 5}, headers=headers).json()
    url = f"/v1/uploads/{up['id']}"
    assert client.patch(url, content=b"12345", headers={**headers, "Upload-Offset": "0"}).status_code == 200
    part = part_path(data_dir, uuid.UUID(str(tenant_id)), uuid.UUID(up["id"]))
    if contents is None:
        part.unlink()
    else:
        part.write_bytes(contents)
    result = client.post(f"{url}/complete", headers=headers)
    assert result.status_code == 409 and "start again" in result.json()["detail"]
    saved = client.get(url, headers=headers).json()
    assert saved["status"] == "pending" and saved["received_bytes"] == 5
    if contents is None:
        assert not part.exists()
    else:
        assert part.read_bytes() == contents
