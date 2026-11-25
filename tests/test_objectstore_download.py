"""Regression coverage for concurrent S3 materialization of immutable Studio sources."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from video_studio.objectstore import S3ObjectStore


class ConcurrentDownload:
    def __init__(self, destination: Path):
        self.destination = destination
        self.ready = Barrier(2)

    def download_file(self, bucket: str, key: str, filename: str) -> None:
        # Both workers must finish writing before either can publish its file.
        # This reproduces the shared temporary pathname race deterministically.
        Path(filename).write_bytes(b"complete source")
        assert not self.destination.exists()
        self.ready.wait(timeout=5)


def test_concurrent_materialization_of_same_source(tmp_path):
    destination = tmp_path / "source"
    client = ConcurrentDownload(destination)
    store = S3ObjectStore(bucket="test", client=client)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(store.get_file, "source", destination) for _ in range(2)]
        for future in futures:
            future.result(timeout=10)
    assert destination.read_bytes() == b"complete source"
    assert list(tmp_path.iterdir()) == [destination]


class InterruptedDownload:
    def __init__(self):
        self.fail = True

    def download_file(self, bucket: str, key: str, filename: str) -> None:
        Path(filename).write_bytes(b"partial" if self.fail else b"complete source")
        if self.fail:
            raise OSError("interrupted transfer")


@pytest.mark.parametrize("existing", [False, True])
def test_failed_materialization_preserves_destination_and_cleans_temp(tmp_path, existing):
    destination = tmp_path / "source"
    if existing:
        destination.write_bytes(b"previous source")
    client = InterruptedDownload()
    store = S3ObjectStore(bucket="test", client=client)
    with pytest.raises(OSError, match="interrupted transfer"):
        store.get_file("source", destination)
    if existing:
        assert destination.read_bytes() == b"previous source"
    else:
        assert not destination.exists()
    assert list(tmp_path.iterdir()) == ([destination] if existing else [])
    client.fail = False
    store.get_file("source", destination)
    assert destination.read_bytes() == b"complete source"
    assert list(tmp_path.iterdir()) == [destination]


def test_successful_materialization_replaces_complete_file(tmp_path):
    destination = tmp_path / "nested" / "source"
    client = InterruptedDownload()
    client.fail = False
    store = S3ObjectStore(bucket="test", client=client)
    store.get_file("source", destination)
    assert destination.read_bytes() == b"complete source"
    assert list(destination.parent.iterdir()) == [destination]
