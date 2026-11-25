"""Byte integrity for native Studio clip bundles, independent of storage and HTTP."""

import hashlib
import re
from pathlib import Path


def file_integrity(path: Path) -> dict:
    """Measure the exact bytes read, without buffering an entire video in memory."""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
            size += len(block)
    if not size:
        raise ValueError("clip file is empty")
    return {"size_bytes": size, "sha256": digest.hexdigest()}


def bundle_integrity(clips: list[dict]) -> dict[str, dict]:
    """Validate an all-or-none integrity contract; old manifests remain readable."""
    if not isinstance(clips, list) or any(
        not isinstance(clip, dict) or not isinstance(clip.get("file"), str) for clip in clips
    ):
        raise ValueError("invalid clip manifest")
    if len({clip["file"] for clip in clips}) != len(clips):
        raise ValueError("duplicate clip filename in manifest")
    if not any("size_bytes" in clip or "sha256" in clip for clip in clips):
        return {}
    expected = {}
    for clip in clips:
        name = clip["file"]
        size, digest = clip.get("size_bytes"), clip.get("sha256")
        if (
            not isinstance(size, int)
            or isinstance(size, bool)
            or size <= 0
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
        ):
            raise ValueError(f"invalid clip integrity metadata for {name}")
        expected[name] = {"size_bytes": size, "sha256": digest}
    return expected


def verify_file(path: Path, expected: dict) -> None:
    """Fail on truncated, replaced or otherwise corrupt bytes before finalizing an export."""
    if path.stat().st_size != expected["size_bytes"] or file_integrity(path) != expected:
        raise ValueError(f"clip integrity check failed for {path.name}")
