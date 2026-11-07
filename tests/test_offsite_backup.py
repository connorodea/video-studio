"""Off-site backup client (video_studio.offsite_backup) against moto's in-process S3 mock."""

import datetime as dt
import hashlib
import json

import boto3
import pytest
from moto import mock_aws

from video_studio import offsite_backup as ob

BUCKET = "vs-offsite-test"
ENV = {
    "VS_BACKUP_S3_BUCKET": BUCKET,
    "VS_BACKUP_S3_ACCESS_KEY": "testing",
    "VS_BACKUP_S3_SECRET_KEY": "testing",
    "VS_BACKUP_S3_REGION": "us-east-1",
}


@pytest.fixture()
def s3(monkeypatch):
    unset = [
        "VS_BACKUP_S3_ENDPOINT_URL",
        "VS_BACKUP_S3_PREFIX",
        "VS_S3_BUCKET",
        "VS_BACKUP_KEEP_DAILY",
        "VS_BACKUP_KEEP_WEEKLY",
    ]
    for name in list(ENV) + unset:
        monkeypatch.delenv(name, raising=False)
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


def _keys(client, prefix=""):
    pages = client.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix)
    return sorted(o["Key"] for page in pages for o in page.get("Contents", []))


# --- retention -------------------------------------------------------------------------------------------------


def _stamps(start: dt.date, days: int) -> list[str]:
    return [(start + dt.timedelta(days=i)).strftime("%Y%m%dT033000Z") for i in range(days)]


def test_retention_keeps_newest_n_daily_and_m_weekly():
    stamps = _stamps(dt.date(2026, 9, 1), 60)  # 2026-09-01 .. 2026-10-30, one per day
    keep = ob.select_keep(stamps, daily=7, weekly=4)
    daily = set(_stamps(dt.date(2026, 10, 24), 7))
    assert daily <= keep
    # Weekly: newest backup of each of the 4 newest ISO weeks. 2026-10-30 is a Friday, so the weeks end on the
    # Sundays 10-25, 10-18, 10-11 and the current (partial) week ending with 10-30.
    weekly = {"20261030T033000Z", "20261025T033000Z", "20261018T033000Z", "20261011T033000Z"}
    assert weekly <= keep
    assert keep == daily | weekly


def test_retention_takes_one_backup_per_day_and_always_keeps_newest():
    stamps = ["20261101T033000Z", "20261101T120000Z", "20261102T033000Z"]
    assert ob.select_keep(stamps, daily=1, weekly=0) == {"20261102T033000Z"}
    assert ob.select_keep(stamps, daily=2, weekly=0) == {"20261102T033000Z", "20261101T120000Z"}
    assert ob.select_keep(stamps, daily=0, weekly=0) == {"20261102T033000Z"}
    assert ob.select_keep([], daily=3, weekly=3) == set()


def test_retention_rejects_negative_counts():
    with pytest.raises(ValueError):
        ob.select_keep(["20261101T033000Z"], daily=-1, weekly=0)


# --- config ----------------------------------------------------------------------------------------------------


def test_missing_config_names_every_missing_variable(monkeypatch, capsys):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    assert ob.main(["list"]) == 3
    err = capsys.readouterr().err
    for name in ("VS_BACKUP_S3_BUCKET", "VS_BACKUP_S3_ACCESS_KEY", "VS_BACKUP_S3_SECRET_KEY"):
        assert name in err


def test_refuses_the_application_bucket(s3, monkeypatch, capsys):
    monkeypatch.setenv("VS_S3_BUCKET", BUCKET)
    assert ob.main(["list"]) == 3
    assert "must not be the application bucket" in capsys.readouterr().err


# --- dumps -----------------------------------------------------------------------------------------------------


def _push(tmp_path, stamp, payload=b"encrypted-dump"):
    f = tmp_path / f"video_studio-{stamp}.dump.gpg"
    f.write_bytes(payload)
    rc = ob.main(["push-dump", "--stamp", stamp, "--file", str(f), "--plain-sha256", "ab" * 32])
    assert rc == 0
    return f


def test_push_dump_writes_file_then_manifest(s3, tmp_path, capsys):
    _push(tmp_path, "20261106T033000Z")
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out == {"stamp": "20261106T033000Z", "bytes": len(b"encrypted-dump")}
    assert _keys(s3) == [
        "video-studio/db/20261106T033000Z/MANIFEST.json",
        "video-studio/db/20261106T033000Z/video_studio-20261106T033000Z.dump.gpg",
    ]
    manifest = json.loads(
        s3.get_object(Bucket=BUCKET, Key="video-studio/db/20261106T033000Z/MANIFEST.json")["Body"].read()
    )
    assert (
        manifest["files"]["video_studio-20261106T033000Z.dump.gpg"]["sha256"]
        == hashlib.sha256(b"encrypted-dump").hexdigest()
    )
    assert manifest["plain_sha256"] == "ab" * 32
    assert manifest["encrypted"] is True


def test_push_dump_rejects_bad_stamp(s3, tmp_path):
    f = tmp_path / "x.gpg"
    f.write_bytes(b"x")
    assert ob.main(["push-dump", "--stamp", "../etc", "--file", str(f), "--plain-sha256", "ab" * 32]) == 2


def _forbid_deletes(monkeypatch, target_cls=ob.Target):
    calls = []

    def boom(self, keys):
        calls.append(keys)
        raise AssertionError("prune must not delete anything with retention off")

    monkeypatch.setattr(target_cls, "delete_keys", boom)
    return calls


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"VS_BACKUP_KEEP_DAILY": "3"},
        {"VS_BACKUP_KEEP_WEEKLY": "2"},
        {"VS_BACKUP_KEEP_DAILY": " ", "VS_BACKUP_KEEP_WEEKLY": ""},
    ],
)
def test_prune_deletes_nothing_unless_both_counts_are_set(s3, tmp_path, monkeypatch, capsys, env):
    # Litigation hold: the default keeps every off-site backup; deleting needs both counts set on purpose.
    for stamp in _stamps(dt.date(2026, 10, 1), 10):
        _push(tmp_path, stamp)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    calls = _forbid_deletes(monkeypatch)
    # Any S3 delete from any client (not only via delete_keys) is recorded.
    from botocore.client import BaseClient

    real_call = BaseClient._make_api_call

    def spy(self, operation, params):
        if operation.startswith("Delete"):
            calls.append((operation, params))
        return real_call(self, operation, params)

    monkeypatch.setattr(BaseClient, "_make_api_call", spy)
    capsys.readouterr()

    assert ob.main(["prune"]) == 0
    out = capsys.readouterr()
    assert "retention off: keeping all off-site backups" in out.err
    assert json.loads(out.out.strip().splitlines()[-1]) == {"retention": "off", "deleted": 0}
    assert calls == []
    assert len(_keys(s3, "video-studio/db/")) == 20


def test_prune_deletes_only_sets_outside_retention(s3, tmp_path, monkeypatch):
    stamps = _stamps(dt.date(2026, 10, 1), 10)
    for stamp in stamps:
        _push(tmp_path, stamp)
    # An incomplete set (no MANIFEST) is never counted and never deleted.
    s3.put_object(Bucket=BUCKET, Key="video-studio/db/20260901T000000Z/partial.gpg", Body=b"x")
    monkeypatch.setenv("VS_BACKUP_KEEP_DAILY", "3")
    monkeypatch.setenv("VS_BACKUP_KEEP_WEEKLY", "2")

    assert ob.main(["prune", "--dry-run"]) == 0
    assert len(_keys(s3, "video-studio/db/")) == 21

    assert ob.main(["prune"]) == 0
    left = {k.split("/")[2] for k in _keys(s3, "video-studio/db/")}
    assert left == set(ob.select_keep(stamps, daily=3, weekly=2)) | {"20260901T000000Z"}
    assert "20261010T033000Z" in left and "20261001T033000Z" not in left


def test_fetch_picks_latest_set_of_the_date_and_verifies(s3, tmp_path, capsys):
    _push(tmp_path, "20261105T033000Z", b"old")
    _push(tmp_path, "20261105T200000Z", b"newer")
    capsys.readouterr()
    dest = tmp_path / "restore"
    assert ob.main(["fetch", "--date", "20261105", "--dest", str(dest)]) == 0
    info = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert info["stamp"] == "20261105T200000Z"
    assert (dest / "video_studio-20261105T200000Z.dump.gpg").read_bytes() == b"newer"
    assert json.loads((dest / "MANIFEST.json").read_text())["stamp"] == "20261105T200000Z"


def test_fetch_latest_and_missing_date(s3, tmp_path, capsys):
    _push(tmp_path, "20261104T033000Z")
    _push(tmp_path, "20261106T033000Z")
    capsys.readouterr()
    assert ob.main(["fetch", "--date", "latest", "--dest", str(tmp_path / "a")]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["stamp"] == "20261106T033000Z"
    assert ob.main(["fetch", "--date", "20261105", "--dest", str(tmp_path / "b")]) == 4
    assert "no complete off-site backup for 20261105" in capsys.readouterr().err


def test_fetch_fails_on_checksum_mismatch(s3, tmp_path, capsys):
    _push(tmp_path, "20261106T033000Z")
    s3.put_object(
        Bucket=BUCKET, Key="video-studio/db/20261106T033000Z/video_studio-20261106T033000Z.dump.gpg", Body=b"tampered"
    )
    assert ob.main(["fetch", "--date", "20261106", "--dest", str(tmp_path / "r")]) == 5
    assert "checksum mismatch" in capsys.readouterr().err


# --- media -----------------------------------------------------------------------------------------------------


def _media(root):
    (root / "tenants" / "t1" / "jobs" / "j1").mkdir(parents=True)
    (root / "tenants" / "t1" / "jobs" / "j1" / "output.mp4").write_bytes(b"mp4" * 10)
    (root / "fonts").mkdir()
    (root / "fonts" / "a.ttf").write_bytes(b"font")
    (root / "tenants" / "t1" / "jobs" / "j1" / "render.mp4.part").write_bytes(b"in progress")


def test_sync_media_is_incremental_and_never_deletes_remote(s3, tmp_path, capsys):
    root = tmp_path / "data"
    _media(root)
    assert ob.main(["sync-media", "--root", str(root), "--stamp", "20261106T033000Z"]) == 0
    first = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert first["uploaded"] == 2 and first["skipped"] == 0
    assert "video-studio/media/files/fonts/a.ttf" in _keys(s3)
    assert not any(k.endswith(".part") for k in _keys(s3))

    (root / "fonts" / "b.ttf").write_bytes(b"new font")
    (root / "fonts" / "a.ttf").unlink()
    assert ob.main(["sync-media", "--root", str(root), "--stamp", "20261107T033000Z"]) == 0
    second = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert second["uploaded"] == 1 and second["skipped"] == 1
    keys = _keys(s3, "video-studio/media/files/")
    assert "video-studio/media/files/fonts/a.ttf" in keys  # deleted locally, kept off-site
    assert "video-studio/media/files/fonts/b.ttf" in keys
    assert "video-studio/media/runs/20261107T033000Z.json" in _keys(s3)


def test_fetch_media_restores_missing_files_and_keeps_existing(s3, tmp_path, capsys):
    root = tmp_path / "data"
    _media(root)
    assert ob.main(["sync-media", "--root", str(root), "--stamp", "20261106T033000Z"]) == 0
    capsys.readouterr()

    target = tmp_path / "restored"
    (target / "fonts").mkdir(parents=True)
    (target / "fonts" / "a.ttf").write_bytes(b"local edit")
    assert ob.main(["fetch-media", "--dest", str(target), "--dry-run"]) == 0
    assert not (target / "tenants").exists()
    capsys.readouterr()

    assert ob.main(["fetch-media", "--dest", str(target)]) == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out == {"restored": 1, "kept_local": 1, "dry_run": False}
    assert (target / "tenants" / "t1" / "jobs" / "j1" / "output.mp4").read_bytes() == b"mp4" * 10
    assert (target / "fonts" / "a.ttf").read_bytes() == b"local edit"
