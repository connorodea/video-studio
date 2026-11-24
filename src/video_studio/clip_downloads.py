"""Discover a native clip bundle from its durable result, not the API host's disk."""

import uuid

from video_studio.clip_integrity import bundle_integrity
from video_studio.storage import SigningError, job_dir, sign

_CLIP_NAMES = frozenset(f"clip-{n}.mp4" for n in range(1, 11))


class ClipManifestError(ValueError):
    pass


class ClipStorageUnavailable(RuntimeError):
    pass


def clip_bundle_names(result: object) -> list[str]:
    if not isinstance(result, dict) or result.get("kind") != "studio_clips":
        raise ClipManifestError("clip job has an invalid bundle manifest")
    clips = result.get("clips")
    if not isinstance(clips, list) or not 1 <= len(clips) <= len(_CLIP_NAMES):
        raise ClipManifestError("clip job has an invalid bundle manifest")
    try:
        bundle_integrity(clips)
    except ValueError as exc:
        raise ClipManifestError("clip job has an invalid bundle manifest") from exc
    names = [clip["file"] for clip in clips]
    if any(name not in _CLIP_NAMES for name in names):
        raise ClipManifestError("clip job has an invalid bundle manifest")
    return [*names, "clips.json"]


def _require_all(names, exists) -> None:
    for name in names:
        if not exists(name):
            raise ClipStorageUnavailable(f"clip bundle file is unavailable: {name}")


def clip_download_links(settings, tenant_id: uuid.UUID, job_id: uuid.UUID, result: object) -> dict[str, str]:
    """Issue links only for the complete, declared bundle on the configured storage backend."""
    names = clip_bundle_names(result)
    if settings.storage_backend == "s3":
        from botocore.exceptions import BotoCoreError, ClientError

        from video_studio.objectstore import from_settings, object_key

        try:
            store = from_settings(settings)
            keys = {name: object_key(tenant_id, job_id, name) for name in names}
            _require_all(names, lambda name: store.exists(keys[name]))
            return {name: store.presigned_get(keys[name], settings.signed_url_ttl_s, name) for name in names}
        except (BotoCoreError, ClientError, OSError, ValueError) as exc:
            raise ClipStorageUnavailable("clip downloads are temporarily unavailable") from exc
    try:
        directory = job_dir(settings.data_dir, tenant_id, job_id)
        _require_all(names, lambda name: (directory / name).is_file())
        return {
            name: f"{settings.public_base_url}/v1/media/"
            + sign(settings.signing_secret, tenant_id, job_id, name, settings.signed_url_ttl_s)
            for name in names
        }
    except (OSError, SigningError) as exc:
        raise ClipStorageUnavailable("clip downloads are temporarily unavailable") from exc
