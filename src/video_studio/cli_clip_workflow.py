"""Client commands for the durable native Studio clipping workflow (no local renderer)."""

import argparse
import json
import math
import re
import time
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx

from video_studio.client import Client, ClientError
from video_studio.clip_integrity import bundle_integrity, verify_file

_ROOT = "/v1/studio/clip-workflows"
_TERMINAL = {"succeeded", "failed", "cancelled"}
_ACTIVE = {"transcribing", "waiting", "clipping"}


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("expected a UUID") from None


def _positive_seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected seconds") from None
    if not math.isfinite(seconds) or not 0 < seconds <= 86400:
        raise argparse.ArgumentTypeError("expected positive seconds, at most 86400")
    return seconds


def _limit(value: str) -> int:
    try:
        limit = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected an integer from 1 to 100") from None
    if not 1 <= limit <= 100:
        raise argparse.ArgumentTypeError("expected an integer from 1 to 100")
    return limit


def _keyed_post(client: Client, path: str, body: dict, key: str) -> dict:
    try:
        return client.studio("POST", path, json=body, headers={"Idempotency-Key": key})
    except httpx.TransportError:
        raise ClientError(
            "request outcome unknown; repeat the identical command with the same idempotency key"
        ) from None


def _status(client: Client, workflow_id: str) -> dict:
    row = client.studio("GET", f"{_ROOT}/{workflow_id}")
    if (
        not isinstance(row, dict)
        or row.get("id") != workflow_id
        or not isinstance(row.get("state"), str)
        or row["state"] not in _ACTIVE | _TERMINAL
    ):
        raise ClientError("invalid clipping workflow response")
    return row


def _wait(client: Client, workflow_id: str, timeout: float, poll: float) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        row = _status(client, workflow_id)
        if row["state"] in _TERMINAL:
            return row
        left = deadline - time.monotonic()
        if left <= 0:
            raise ClientError(f"workflow {workflow_id} still {row['state']}; resume with status or wait")
        time.sleep(min(left, poll))


def _clip_names(clips: object) -> list[str]:
    if not isinstance(clips, list) or not clips or len(clips) > 10:
        raise ClientError("clip job did not return a valid nonempty bundle")
    names: list[str] = []
    for clip in clips:
        name = clip.get("file") if isinstance(clip, dict) else None
        if not isinstance(name, str) or not re.fullmatch(r"clip-(?:[1-9]|10)\.mp4", name) or name in names:
            raise ClientError("clip job returned an invalid or duplicate filename")
        names.append(name)
    return names


def _signed_link(links: dict, name: str) -> str:
    url = links.get(name) if isinstance(links, dict) else None
    if not isinstance(url, str):
        raise ClientError(f"clip bundle is missing {name}")
    try:
        parsed = urlsplit(url)
        valid = parsed.scheme in {"http", "https"} and parsed.hostname and not (
            parsed.username or parsed.password or parsed.fragment
        )
    except ValueError:
        valid = False
    if not valid:
        raise ClientError(f"invalid signed file URL for {name}")
    return url


def _confirm_export(client: Client, job_id: str) -> str:
    """A receipt failure must not turn an already saved export into a failed download."""
    path = f"/v1/jobs/{job_id}/clip-export-confirmation"
    for _ in range(2):
        try:
            receipt = client.studio("POST", path, json={"confirm_downloaded": True})
        except httpx.TransportError:
            continue  # same job, same assertion; the server records it at most once
        except (ClientError, ValueError):
            return "unknown"
        if (
            isinstance(receipt, dict)
            and receipt.get("job_id") == job_id
            and isinstance(receipt.get("download_confirmed_at"), str)
            and receipt["download_confirmed_at"]
        ):
            return "recorded"
        return "unknown"
    return "unknown"


def _download_bundle(client: Client, workflow_id: str, output: Path) -> dict:
    workflow = _status(client, workflow_id)
    if workflow["state"] != "succeeded":
        raise ClientError(f"workflow {workflow_id} is {workflow['state']}; wait for success before downloading")
    try:
        job_id = str(uuid.UUID(workflow["clips_job_id"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ClientError("successful workflow has no valid clip job") from None
    job = client.job(job_id)
    result = job.get("result") if isinstance(job, dict) else None
    if (
        not isinstance(job, dict)
        or job.get("id") != job_id
        or job.get("status") != "succeeded"
        or job.get("kind") != "studio_clips"
        or not isinstance(result, dict)
        or result.get("kind") != "studio_clips"
        or not isinstance(workflow.get("project_id"), str)
        or result.get("project_id") != workflow["project_id"]
    ):
        raise ClientError("workflow clip job is not a matching successful native bundle")
    clips = result.get("clips")
    names = [*_clip_names(clips), "clips.json"]
    try:
        expected = bundle_integrity(clips)
    except ValueError as exc:
        raise ClientError(str(exc)) from None
    output = output.expanduser().absolute()
    if output.exists() or output.is_symlink():
        # A prior command may have saved every byte but lost its acknowledgement.
        # Only a complete, checksummed native bundle can be resumed; never modify
        # an existing destination, follow its symlinks or trust a legacy manifest.
        try:
            if not expected or output.is_symlink() or not output.is_dir():
                raise ValueError("not a verified bundle directory")
            if {entry.name for entry in output.iterdir()} != set(names):
                raise ValueError("bundle files do not match")
            for name in names:
                path = output / name
                if path.is_symlink() or not path.is_file():
                    raise ValueError("not a regular bundle file")
                if name in expected:
                    verify_file(path, expected[name])
            if json.loads((output / "clips.json").read_text(encoding="utf-8")) != clips:
                raise ValueError("bundle manifest does not match")
        except (OSError, ValueError) as exc:
            raise ClientError(
                f"output directory already exists: {output}; cannot verify it as this bundle; choose a new directory"
            ) from exc
        return {
            "workflow_id": workflow_id,
            "job_id": job_id,
            "directory": str(output),
            "files": names,
            "integrity": "sha256-verified",
            "confirmation": _confirm_export(client, job_id),
            "resumed": True,
        }
    links = client.files(job_id)
    for name in names:
        _signed_link(links, name)
    output.parent.mkdir(parents=True, exist_ok=True)
    # Stage privately on the destination filesystem. Never expose a partial bundle,
    # reuse an old .part file, or write a server-supplied arbitrary filename.
    with TemporaryDirectory(prefix=".aividio-clips-", dir=output.parent) as temporary:
        stage = Path(temporary)
        for name in names:
            try:
                try:
                    client.download(_signed_link(links, name), stage / name)
                except ClientError as exc:
                    if exc.status not in (401, 403):
                        raise
                    links = client.files(job_id)
                    client.download(_signed_link(links, name), stage / name)
            except httpx.TransportError:
                raise ClientError(f"download interrupted for {name}; retry the download command") from None
            if not (stage / name).is_file() or not (stage / name).stat().st_size:
                raise ClientError(f"download returned an empty file: {name}")
            if name in expected:
                try:
                    verify_file(stage / name, expected[name])
                except ValueError as exc:
                    raise ClientError(str(exc)) from None
        try:
            manifest = json.loads((stage / "clips.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ClientError("downloaded clip manifest is invalid") from None
        if manifest != clips:
            raise ClientError("downloaded clip manifest does not match the native job result")
        if output.exists() or output.is_symlink():
            raise ClientError(f"output directory already exists: {output}; choose a new directory")
        try:
            stage.rename(output)
        except OSError as exc:
            raise ClientError(f"could not finalize the clip bundle: {exc.strerror}") from None
    return {
        "workflow_id": workflow_id,
        "job_id": job_id,
        "directory": str(output),
        "files": names,
        "integrity": "sha256-verified" if expected else "legacy-unverified",
        "confirmation": _confirm_export(client, job_id),
        "resumed": False,
    }


def _run(args: argparse.Namespace) -> int:
    from video_studio import cli

    client = cli._client()
    command = args.clip_workflow_cmd
    try:
        if command == "project":
            body = {"upload_id": args.upload_id, "folder": args.folder}
            if args.name is not None:
                body["name"] = args.name
            row = _keyed_post(client, "/v1/studio/projects", body, args.idempotency_key)
        elif command == "start":
            body = {
                "count": args.count,
                "min_seconds": args.min_seconds,
                "max_seconds": args.max_seconds,
                "caption_style": args.caption_style,
            }
            row = _keyed_post(
                client, f"/v1/studio/projects/{args.project_id}/clip-workflows", body, args.idempotency_key
            )
        elif command == "list":
            params = {"limit": args.limit, "active_only": args.active_only}
            params.update(
                {k: v for k, v in (("project_id", args.project_id), ("before", args.before)) if v is not None}
            )
            row = client.studio("GET", _ROOT, params=params)
        elif command == "status":
            row = _status(client, args.workflow_id)
        elif command == "cancel":
            row = client.studio("POST", f"{_ROOT}/{args.workflow_id}/cancel")
        elif command == "wait":
            row = _wait(client, args.workflow_id, args.timeout, args.poll)
        else:
            row = _download_bundle(client, args.workflow_id, Path(args.out or f"clips-{args.workflow_id}"))
    except httpx.TransportError:
        raise ClientError("API connection interrupted; inspect the workflow status before retrying") from None
    except OSError as exc:
        raise ClientError(f"local file operation failed: {exc.strerror}") from None
    print(json.dumps(row, indent=2))
    return int(command == "wait" and row["state"] != "succeeded")


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("clip-workflow", help="Create, resume and download native Studio clip bundles")
    commands = p.add_subparsers(dest="clip_workflow_cmd", required=True)
    p = commands.add_parser("project", help="Create a Studio project from a ready upload")
    p.add_argument("upload_id", type=_uuid)
    p.add_argument("--name")
    p.add_argument("--folder", default="/")
    p.add_argument("--idempotency-key", required=True, type=_uuid, help="save this UUID before sending; reuse on retry")
    p = commands.add_parser("start", help="Start a durable server-owned transcript and clip workflow")
    p.add_argument("project_id", type=_uuid)
    p.add_argument("--idempotency-key", required=True, type=_uuid, help="save this UUID before sending; reuse on retry")
    p.add_argument("--count", type=int, default=3)
    p.add_argument("--min-seconds", type=int, default=20)
    p.add_argument("--max-seconds", type=int, default=60)
    captions = p.add_mutually_exclusive_group()
    captions.add_argument("--caption-style", default="pop")
    captions.add_argument("--no-captions", dest="caption_style", action="store_const", const=None)
    p = commands.add_parser("list", help="Discover your workflows, including after changing devices")
    p.add_argument("--project-id", type=_uuid)
    p.add_argument("--active-only", action="store_true")
    p.add_argument("--before", type=_uuid)
    p.add_argument("--limit", type=_limit, default=20)
    for name in ("status", "cancel", "wait", "download"):
        p = commands.add_parser(name)
        p.add_argument("workflow_id", type=_uuid)
        if name == "wait":
            p.add_argument("--timeout", type=_positive_seconds, default=3600)
            p.add_argument("--poll", type=_positive_seconds, default=3)
        elif name == "download":
            p.add_argument("--out", help="new destination directory (default: clips-<workflow UUID>)")
    for child in commands.choices.values():
        child.set_defaults(func=_run)
