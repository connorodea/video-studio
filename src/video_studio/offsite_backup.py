"""Off-server copies of the nightly database dump and of the /data media volume.

Runs inside the application image (``python -m video_studio.offsite_backup``), so it reuses boto3, which the app
already ships for its S3 artifact store; the server needs no rclone, aws-cli or new package. Called by
deploy/server/vs-backup.sh (push) and deploy/server/vs-restore.sh (fetch).

Layout under ``s3://$VS_BACKUP_S3_BUCKET/$VS_BACKUP_S3_PREFIX/``::

    db/<stamp>/<dump>.gpg        gpg-encrypted pg_dump (encrypted on the host before it reaches this module)
    db/<stamp>/MANIFEST.json     written last: a set without it is incomplete and is never restored or pruned
    media/files/<relpath>        mirror of /data; files deleted locally are kept here
    media/index.json             relpath -> size, mtime_ns, sha256 of what was uploaded (makes the copy incremental)
    media/runs/<stamp>.json      what one run uploaded

Retention (``prune``) is OFF by default because of the litigation hold: nothing off-site is deleted unless BOTH
VS_BACKUP_KEEP_DAILY and VS_BACKUP_KEEP_WEEKLY are set (that needs Connor's written OK). When both are set it
deletes db/ sets outside the newest N days plus newest M ISO weeks. Media and the server's own disk are never
deleted by this module.

Exit codes: 0 ok, 2 bad arguments, 3 missing or unsafe configuration, 4 no such backup, 5 verification failed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path

STAMP_RE = re.compile(r"^\d{8}T\d{6}Z$")
SKIP_SUFFIXES = (".part", ".tmp", ".download")
_CHUNK = 1024 * 1024


class ConfigError(Exception):
    pass


class NotFound(Exception):
    pass


class VerifyError(Exception):
    pass


def select_keep(stamps: Iterable[str], daily: int, weekly: int) -> set[str]:
    """Stamps to keep: the newest backup of each of the newest `daily` days and of the newest `weekly` ISO weeks.

    The newest backup is always kept, even with both counts at zero.
    """
    if daily < 0 or weekly < 0:
        raise ValueError("retention counts must be >= 0")
    ordered = sorted(set(stamps), reverse=True)
    if not ordered:
        return set()
    keep = {ordered[0]}
    days: set[dt.date] = set()
    weeks: set[tuple[int, int]] = set()
    for stamp in ordered:
        day = dt.datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").date()
        week = tuple(day.isocalendar())[:2]
        if day not in days and len(days) < daily:
            days.add(day)
            keep.add(stamp)
        if week not in weeks and len(weeks) < weekly:
            weeks.add(week)
            keep.add(stamp)
    return keep


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from None
    if value < 0:
        raise ConfigError(f"{name} must be >= 0")
    return value


class Target:
    """One bucket + prefix. Every key this module writes is built here, under the prefix."""

    def __init__(self, client, bucket: str, prefix: str, aws: bool) -> None:
        self.client = client
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.aws = aws

    @classmethod
    def from_env(cls) -> Target:
        required = ("VS_BACKUP_S3_BUCKET", "VS_BACKUP_S3_ACCESS_KEY", "VS_BACKUP_S3_SECRET_KEY")
        missing = [name for name in required if not os.environ.get(name, "").strip()]
        if missing:
            raise ConfigError(
                "off-site backup is not configured; missing "
                + ", ".join(missing)
                + " (see deploy/server/offsite.env.example)"
            )
        bucket = os.environ["VS_BACKUP_S3_BUCKET"].strip()
        if bucket == os.environ.get("VS_S3_BUCKET", "").strip():
            raise ConfigError("VS_BACKUP_S3_BUCKET must not be the application bucket (VS_S3_BUCKET)")
        import boto3
        from botocore.config import Config

        endpoint = os.environ.get("VS_BACKUP_S3_ENDPOINT_URL", "").strip() or None
        config = Config(signature_version="s3v4", retries={"max_attempts": 10, "mode": "standard"})
        if endpoint:
            config = config.merge(Config(s3={"addressing_style": "path"}))
        client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name=os.environ.get("VS_BACKUP_S3_REGION", "").strip() or "us-east-1",
            aws_access_key_id=os.environ["VS_BACKUP_S3_ACCESS_KEY"].strip(),
            aws_secret_access_key=os.environ["VS_BACKUP_S3_SECRET_KEY"].strip(),
            config=config,
        )
        prefix = os.environ.get("VS_BACKUP_S3_PREFIX", "").strip() or "video-studio"
        return cls(client, bucket, prefix, aws=endpoint is None)

    def key(self, *parts: str) -> str:
        return "/".join([self.prefix, *parts])

    def put_file(self, key: str, path: Path) -> None:
        extra = {"ServerSideEncryption": "AES256"} if self.aws else {}
        self.client.upload_file(str(path), self.bucket, key, ExtraArgs=extra or None)

    def put_json(self, key: str, data) -> None:
        extra = {"ServerSideEncryption": "AES256"} if self.aws else {}
        body = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()
        self.client.put_object(Bucket=self.bucket, Key=key, Body=body, ContentType="application/json", **extra)

    def get_json(self, key: str):
        from botocore.exceptions import ClientError

        try:
            body = self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "404", "NotFound"}:
                return None
            raise
        return json.loads(body)

    def get_file(self, key: str, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".download")
        self.client.download_file(self.bucket, key, str(tmp))
        tmp.replace(path)

    def list_keys(self, prefix: str) -> list[str]:
        pages = self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix)
        return [obj["Key"] for page in pages for obj in page.get("Contents", [])]

    def delete_keys(self, keys: list[str]) -> None:
        for start in range(0, len(keys), 1000):
            batch = [{"Key": k} for k in keys[start : start + 1000]]
            self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": batch, "Quiet": True})

    def db_sets(self) -> dict[str, list[str]]:
        """stamp -> keys, for every db/<stamp>/ set (complete or not)."""
        base = self.key("db") + "/"
        sets: dict[str, list[str]] = {}
        for key in self.list_keys(base):
            stamp = key[len(base) :].split("/", 1)[0]
            if STAMP_RE.match(stamp):
                sets.setdefault(stamp, []).append(key)
        return sets

    def complete_stamps(self) -> list[str]:
        return sorted(s for s, keys in self.db_sets().items() if self.key("db", s, "MANIFEST.json") in keys)


def _emit(data) -> None:
    print(json.dumps(data, sort_keys=True), flush=True)


def cmd_push_dump(target: Target, args) -> int:
    if not STAMP_RE.match(args.stamp):
        print(f"bad --stamp {args.stamp!r}; expected YYYYMMDDTHHMMSSZ", file=sys.stderr)
        return 2
    if not re.fullmatch(r"[0-9a-f]{64}", args.plain_sha256):
        print("--plain-sha256 must be a sha256 hex digest", file=sys.stderr)
        return 2
    path = Path(args.file)
    if not path.is_file() or path.stat().st_size == 0:
        print(f"dump file {path} is missing or empty", file=sys.stderr)
        return 2
    size = path.stat().st_size
    target.put_file(target.key("db", args.stamp, path.name), path)
    manifest = {
        "stamp": args.stamp,
        "created_at": dt.datetime.now(dt.UTC).isoformat(),
        "encrypted": path.suffix == ".gpg",
        "dump": path.name,
        "plain_sha256": args.plain_sha256,
        "files": {path.name: {"sha256": _sha256(path), "bytes": size}},
    }
    target.put_json(target.key("db", args.stamp, "MANIFEST.json"), manifest)
    _emit({"stamp": args.stamp, "bytes": size})
    return 0


def cmd_prune(target: Target, args) -> int:
    names = ("VS_BACKUP_KEEP_DAILY", "VS_BACKUP_KEEP_WEEKLY")
    if not all(os.environ.get(name, "").strip() for name in names):
        print(
            "retention off: keeping all off-site backups (set both " + " and ".join(names) + " to prune)",
            file=sys.stderr,
        )
        _emit({"retention": "off", "deleted": 0})
        return 0
    daily = _int_env("VS_BACKUP_KEEP_DAILY", 0)
    weekly = _int_env("VS_BACKUP_KEEP_WEEKLY", 0)
    sets = target.db_sets()
    complete = [s for s, keys in sets.items() if target.key("db", s, "MANIFEST.json") in keys]
    keep = select_keep(complete, daily, weekly)
    drop = sorted(s for s in complete if s not in keep)
    if not args.dry_run:
        for stamp in drop:
            target.delete_keys(sets[stamp])
    _emit({"kept": len(keep), "deleted": len(drop), "deleted_stamps": drop, "dry_run": bool(args.dry_run)})
    return 0


def cmd_list(target: Target, args) -> int:
    for stamp in target.complete_stamps():
        print(stamp)
    return 0


def _pick_stamp(stamps: list[str], date: str) -> str:
    if date == "latest":
        if not stamps:
            raise NotFound("no complete off-site backup exists")
        return stamps[-1]
    if not re.fullmatch(r"\d{8}(T\d{6}Z)?", date.replace("-", "")):
        raise ValueError(f"bad date {date!r}; use YYYYMMDD, YYYY-MM-DD, a full stamp or 'latest'")
    wanted = date.replace("-", "")
    matches = [s for s in stamps if s.startswith(wanted)]
    if not matches:
        raise NotFound(f"no complete off-site backup for {date}")
    return matches[-1]


def cmd_fetch(target: Target, args) -> int:
    try:
        stamp = _pick_stamp(target.complete_stamps(), args.date)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    dest = Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)
    manifest = target.get_json(target.key("db", stamp, "MANIFEST.json"))
    for name, meta in manifest["files"].items():
        if "/" in name or name.startswith("."):
            raise VerifyError(f"unsafe file name in manifest: {name!r}")
        local = dest / name
        target.get_file(target.key("db", stamp, name), local)
        got = _sha256(local)
        if got != meta["sha256"]:
            raise VerifyError(f"checksum mismatch for {name}: manifest {meta['sha256']}, downloaded {got}")
    (dest / "MANIFEST.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    _emit({"stamp": stamp, "dump": manifest["dump"], "plain_sha256": manifest["plain_sha256"], "dir": str(dest)})
    return 0


def _walk(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if name.endswith(SKIP_SUFFIXES) or path.is_symlink() or not path.is_file():
                continue
            yield path.relative_to(root).as_posix(), path


def cmd_sync_media(target: Target, args) -> int:
    if not STAMP_RE.match(args.stamp):
        print(f"bad --stamp {args.stamp!r}", file=sys.stderr)
        return 2
    root = Path(args.root)
    if not root.is_dir():
        print(f"media root {root} is not a directory", file=sys.stderr)
        return 2
    index_key = target.key("media", "index.json")
    index: dict[str, dict] = target.get_json(index_key) or {}
    uploaded = skipped = vanished = 0
    uploaded_bytes = 0
    for rel, path in _walk(root):
        try:
            st = path.stat()
        except FileNotFoundError:
            vanished += 1  # a job finished and was purged mid-run
            continue
        known = index.get(rel)
        if known and known["size"] == st.st_size and known["mtime_ns"] == st.st_mtime_ns:
            skipped += 1
            continue
        target.put_file(target.key("media", "files", rel), path)
        index[rel] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": _sha256(path)}
        uploaded += 1
        uploaded_bytes += st.st_size
        if uploaded % 200 == 0:
            target.put_json(index_key, index)  # bound the redo after a crash
    target.put_json(index_key, index)
    summary = {
        "stamp": args.stamp,
        "uploaded": uploaded,
        "uploaded_bytes": uploaded_bytes,
        "skipped": skipped,
        "vanished": vanished,
        "files_offsite": len(index),
    }
    target.put_json(target.key("media", "runs", f"{args.stamp}.json"), summary)
    _emit(summary)
    return 0


def cmd_fetch_media(target: Target, args) -> int:
    dest = Path(args.dest)
    index: dict[str, dict] = target.get_json(target.key("media", "index.json")) or {}
    restored = kept = 0
    for rel, meta in sorted(index.items()):
        parts = Path(rel).parts
        if Path(rel).is_absolute() or ".." in parts:
            raise VerifyError(f"unsafe path in media index: {rel!r}")
        local = dest / rel
        if local.exists():
            kept += 1  # never overwrite what is on disk
            continue
        if not args.dry_run:
            target.get_file(target.key("media", "files", rel), local)
            got = _sha256(local)
            if got != meta["sha256"]:
                local.rename(local.with_name(local.name + ".bad"))
                raise VerifyError(f"checksum mismatch for media file {rel}")
        restored += 1
    _emit({"restored": restored, "kept_local": kept, "dry_run": bool(args.dry_run)})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m video_studio.offsite_backup", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("push-dump", help="upload one encrypted dump, then its MANIFEST.json")
    p.add_argument("--stamp", required=True)
    p.add_argument("--file", required=True)
    p.add_argument("--plain-sha256", required=True, help="sha256 of the unencrypted dump, checked after decrypting")
    p = sub.add_parser(
        "prune",
        help="delete old db/ sets; does nothing unless VS_BACKUP_KEEP_DAILY and VS_BACKUP_KEEP_WEEKLY are both set",
    )
    p.add_argument("--dry-run", action="store_true")
    sub.add_parser("list", help="print complete db/ stamps, oldest first")
    p = sub.add_parser("fetch", help="download and checksum one db/ set")
    p.add_argument("--date", required=True, help="YYYYMMDD, YYYY-MM-DD, full stamp, or 'latest'")
    p.add_argument("--dest", required=True)
    p = sub.add_parser("sync-media", help="upload new or changed files under --root")
    p.add_argument("--root", required=True)
    p.add_argument("--stamp", required=True)
    p = sub.add_parser("fetch-media", help="download media files missing under --dest; never overwrites")
    p.add_argument("--dest", required=True)
    p.add_argument("--dry-run", action="store_true")
    return parser


COMMANDS = {
    "push-dump": cmd_push_dump,
    "prune": cmd_prune,
    "list": cmd_list,
    "fetch": cmd_fetch,
    "sync-media": cmd_sync_media,
    "fetch-media": cmd_fetch_media,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        target = Target.from_env()
        return COMMANDS[args.cmd](target, args)
    except ConfigError as exc:
        print(f"offsite-backup: {exc}", file=sys.stderr)
        return 3
    except NotFound as exc:
        print(f"offsite-backup: {exc}", file=sys.stderr)
        return 4
    except VerifyError as exc:
        print(f"offsite-backup: VERIFY FAILED: {exc}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    sys.exit(main())
