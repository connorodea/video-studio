"""The native upload client never completes a corrupt or stalled byte stream."""

import httpx
import pytest

from video_studio.client import Client, ClientConfig, ClientError


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("video_studio.client.time.sleep", lambda _: None)


def run_upload(path, handler, progress=lambda *_: None):
    with httpx.Client(base_url="http://upload.test", transport=httpx.MockTransport(handler)) as http:
        return Client(ClientConfig("http://upload.test", "test-key"), http=http).upload(path, progress)


@pytest.mark.parametrize("reply", [0, -1, 5, True, "4", 2, None])
def test_invalid_chunk_ack_never_completes(tmp_path, reply):
    path = tmp_path / "talk.mp4"
    path.write_bytes(b"abcdefgh")
    calls = []

    def handler(request):
        calls.append(request.method)
        if request.url.path == "/v1/uploads":
            return httpx.Response(201, json={"id": "u1", "chunk_size": 4})
        assert calls == ["POST", "PATCH"], "client must reject the first invalid acknowledgement"
        return httpx.Response(200, json={"received_bytes": reply})

    with pytest.raises(ClientError, match="offset|acknowledgement"):
        run_upload(path, handler)
    assert calls == ["POST", "PATCH"]


@pytest.mark.parametrize("transport_failure", [False, True])
def test_stalled_recovery_is_bounded(tmp_path, transport_failure):
    path = tmp_path / "talk.mp4"
    path.write_bytes(b"abcd")
    patches = 0

    def handler(request):
        nonlocal patches
        if request.url.path == "/v1/uploads":
            return httpx.Response(201, json={"id": "u1", "chunk_size": 4})
        if request.method == "GET":
            return httpx.Response(200, json={"received_bytes": 0})
        assert request.method == "PATCH"
        patches += 1
        assert patches <= 6, "upload recovery loop was not bounded"
        if transport_failure:
            raise httpx.WriteError("lost request")
        return httpx.Response(409, headers={"Upload-Offset": "0"})

    with pytest.raises(ClientError, match="no progress"):
        run_upload(path, handler)
    assert patches == 6


def test_recovery_reports_forward_progress_without_resending_committed_chunks(tmp_path):
    path = tmp_path / "talk.mp4"
    data = b"abcdefghij"
    path.write_bytes(data)
    received = bytearray()
    offsets = []
    progress = []

    def handler(request):
        if request.url.path == "/v1/uploads":
            return httpx.Response(201, json={"id": "u1", "chunk_size": 4})
        if request.method == "GET":
            return httpx.Response(200, json={"received_bytes": len(received)})
        if request.method == "PATCH":
            offset = int(request.headers["Upload-Offset"])
            assert offset == len(received)
            offsets.append(offset)
            received.extend(request.content)
            if offset == 0:
                raise httpx.WriteError("lost acknowledgement")
            if offset == 4:
                return httpx.Response(409, headers={"Upload-Offset": str(len(received))})
            return httpx.Response(200, json={"received_bytes": len(received)})
        assert request.url.path == "/v1/uploads/u1/complete"
        assert bytes(received) == data
        return httpx.Response(200, json={"status": "ready"})

    assert run_upload(path, handler, lambda sent, total: progress.append((sent, total))) == {"status": "ready"}
    assert offsets == [0, 4, 8]
    assert progress == [(4, 10), (8, 10), (10, 10)]


def test_transport_recovery_rejects_offset_past_sent_bytes(tmp_path):
    path = tmp_path / "talk.mp4"
    path.write_bytes(b"abcdefgh")

    def handler(request):
        if request.url.path == "/v1/uploads":
            return httpx.Response(201, json={"id": "u1", "chunk_size": 4})
        if request.method == "PATCH":
            raise httpx.WriteError("lost acknowledgement")
        if request.method == "GET":
            return httpx.Response(200, json={"received_bytes": 8})
        pytest.fail("must not complete after skipping bytes")

    with pytest.raises(ClientError, match="invalid upload offset"):
        run_upload(path, handler)


def test_source_truncation_stops_before_another_chunk(tmp_path):
    path = tmp_path / "talk.mp4"
    path.write_bytes(b"abcdefgh")
    patches = 0

    def handler(request):
        nonlocal patches
        if request.url.path == "/v1/uploads":
            return httpx.Response(201, json={"id": "u1", "chunk_size": 4})
        assert request.method == "PATCH"
        patches += 1
        assert patches == 1
        path.write_bytes(b"abcd")
        return httpx.Response(200, json={"received_bytes": 4})

    with pytest.raises(ClientError, match="source file changed"):
        run_upload(path, handler)


def test_file_change_after_final_chunk_does_not_complete(tmp_path):
    path = tmp_path / "talk.mp4"
    path.write_bytes(b"abcd")

    def handler(request):
        if request.url.path == "/v1/uploads":
            return httpx.Response(201, json={"id": "u1", "chunk_size": 4})
        assert request.method == "PATCH"
        path.write_bytes(b"abcde")
        return httpx.Response(200, json={"received_bytes": 4})

    with pytest.raises(ClientError, match="source file changed"):
        run_upload(path, handler)


def test_successful_upload_keeps_exact_final_chunk(tmp_path):
    path = tmp_path / "talk.mp4"
    path.write_bytes(b"abcdef")
    chunks = []

    def handler(request):
        if request.url.path == "/v1/uploads":
            return httpx.Response(201, json={"id": "u1", "chunk_size": 4})
        if request.method == "PATCH":
            chunks.append(request.content)
            return httpx.Response(200, json={"received_bytes": sum(map(len, chunks))})
        return httpx.Response(200, json={"status": "ready"})

    assert run_upload(path, handler) == {"status": "ready"}
    assert chunks == [b"abcd", b"ef"]
