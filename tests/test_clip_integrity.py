import hashlib

import pytest

from video_studio.clip_integrity import bundle_integrity, file_integrity, verify_file


def test_streamed_measurement_and_verification(tmp_path):
    path = tmp_path / "clip-1.mp4"
    data = b"abc" * 800_000
    path.write_bytes(data)
    measured = file_integrity(path)
    assert measured == {"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    verify_file(path, measured)
    path.write_bytes(b"def" * 800_000)
    with pytest.raises(ValueError, match="integrity check failed"):
        verify_file(path, measured)
    path.write_bytes(data[:-1])
    with pytest.raises(ValueError, match="integrity check failed"):
        verify_file(path, measured)


def test_empty_file_is_rejected(tmp_path):
    path = tmp_path / "clip-1.mp4"
    path.touch()
    with pytest.raises(ValueError, match="empty"):
        file_integrity(path)


def test_legacy_and_complete_manifests():
    legacy = [{"file": "clip-1.mp4"}, {"file": "clip-2.mp4"}]
    assert bundle_integrity(legacy) == {}
    integrity = {"size_bytes": 123, "sha256": "a" * 64}
    assert bundle_integrity([{**clip, **integrity} for clip in legacy]) == {
        clip["file"]: integrity for clip in legacy
    }


@pytest.mark.parametrize(
    "metadata",
    [
        {},
        {"size_bytes": 5},
        {"sha256": "a" * 64},
        {"size_bytes": True, "sha256": "a" * 64},
        {"size_bytes": 0, "sha256": "a" * 64},
        {"size_bytes": -1, "sha256": "a" * 64},
        {"size_bytes": 1.5, "sha256": "a" * 64},
        {"size_bytes": 5, "sha256": "not-a-checksum"},
    ],
)
def test_partial_or_invalid_metadata_is_not_treated_as_legacy(metadata):
    clips = [
        {"file": "clip-1.mp4", "size_bytes": 5, "sha256": "a" * 64},
        {"file": "clip-2.mp4", **metadata},
    ]
    with pytest.raises(ValueError, match="invalid clip integrity metadata for clip-2.mp4"):
        bundle_integrity(clips)


@pytest.mark.parametrize("clips", [None, {}, [None], [{"sha256": "a" * 64}]])
def test_invalid_manifest_structure(clips):
    with pytest.raises(ValueError, match="invalid clip manifest"):
        bundle_integrity(clips)


def test_duplicate_manifest_names():
    with pytest.raises(ValueError, match="duplicate clip filename"):
        bundle_integrity([{"file": "clip-1.mp4"}, {"file": "clip-1.mp4"}])
