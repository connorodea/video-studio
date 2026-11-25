"""Regression tests for the native CLI signed-file transfer."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier

import httpx
import pytest

from video_studio.client import Client, ClientError


class BrokenStream(httpx.SyncByteStream):
    def __iter__(self):
        yield b"partial"
        raise httpx.ReadError("interrupted")


class SynchronizedStream(httpx.SyncByteStream):
    def __init__(self, payload, barrier):
        self.payload = payload
        self.barrier = barrier

    def __iter__(self):
        yield self.payload[:2]
        self.barrier.wait(timeout=5)
        yield self.payload[2:]


def install_transport(monkeypatch, handler):
    @contextmanager
    def stream(method, url, **kwargs):
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with client.stream(method, url, **kwargs) as response:
                yield response

    monkeypatch.setattr(httpx, "stream", stream)


def download(url, dest):
    # The real method does not use the API client's authenticated HTTP session.
    return Client.download(None, url, dest)


@pytest.mark.parametrize(
    "status,headers",
    [(206, {"Content-Range": "bytes 0-2/9"}), (204, {}), (200, {"Content-Range": "bytes 0-2/9"}), (403, {})],
)
def test_nonfull_response_preserves_destination(monkeypatch, tmp_path, status, headers):
    dest = tmp_path / "clip.mp4"
    dest.write_bytes(b"original")
    install_transport(monkeypatch, lambda req: httpx.Response(status, headers=headers, content=b"bad"))
    with pytest.raises(ClientError) as exc:
        download("https://storage.example/clip", dest)
    assert exc.value.status == status
    assert dest.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [dest]


def test_interruption_cleans_staging_and_preserves_destination(monkeypatch, tmp_path):
    dest = tmp_path / "clip.mp4"
    dest.write_bytes(b"original")
    install_transport(monkeypatch, lambda req: httpx.Response(200, stream=BrokenStream()))
    with pytest.raises(httpx.ReadError):
        download("https://storage.example/clip", dest)
    assert dest.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [dest]


def test_independent_concurrent_downloads(monkeypatch, tmp_path):
    barrier = Barrier(2)
    payloads = {"/a": b"abcdefgh", "/b": b"1234567890"}
    install_transport(
        monkeypatch,
        lambda req: httpx.Response(200, stream=SynchronizedStream(payloads[req.url.path], barrier)),
    )
    dest = tmp_path / "clip.mp4"
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(download, f"https://storage.example{path}", dest) for path in payloads]
        for future in futures:
            assert future.result(timeout=10) == dest
    assert dest.read_bytes() in payloads.values()
    assert list(tmp_path.iterdir()) == [dest]


def test_existing_part_symlink_is_not_followed(monkeypatch, tmp_path):
    dest = tmp_path / "clip.mp4"
    unrelated = tmp_path / "unrelated"
    unrelated.write_bytes(b"preserve")
    partial = tmp_path / "clip.mp4.part"
    partial.symlink_to(unrelated)
    install_transport(monkeypatch, lambda req: httpx.Response(200, content=b"clip"))
    assert download("https://storage.example/clip", dest) == dest
    assert dest.read_bytes() == b"clip"
    assert unrelated.read_bytes() == b"preserve"
    assert partial.is_symlink()


def test_full_response_uses_no_api_auth(monkeypatch, tmp_path):
    def handler(request):
        assert request.method == "GET"
        assert "authorization" not in request.headers
        return httpx.Response(200, content=b"complete")

    install_transport(monkeypatch, handler)
    dest = tmp_path / "nested" / "clip.mp4"
    assert download("https://storage.example/clip?signature=test", dest) == dest
    assert dest.read_bytes() == b"complete"
    assert list(dest.parent.iterdir()) == [dest]


def test_empty_video_preserves_destination(monkeypatch, tmp_path):
    dest = tmp_path / "clip.mp4"
    dest.write_bytes(b"original")
    install_transport(monkeypatch, lambda req: httpx.Response(200, content=b""))
    with pytest.raises(ClientError, match="empty video"):
        download("https://storage.example/clip", dest)
    assert dest.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [dest]


def test_empty_nonvideo_artifact_is_allowed(monkeypatch, tmp_path):
    dest = tmp_path / "transcript.txt"
    install_transport(monkeypatch, lambda req: httpx.Response(200, content=b""))
    assert download("https://storage.example/transcript", dest) == dest
    assert dest.read_bytes() == b""
    assert list(tmp_path.iterdir()) == [dest]
