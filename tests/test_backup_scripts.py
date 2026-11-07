"""deploy/server/vs-backup.sh and vs-restore.sh run with fake docker/gpg on PATH (no Docker, no network).

The fakes append one line per call to $CALLS, so the tests can check order (upload after dump) and that a
verify-only restore never points pg_restore at a database.
"""

import os
import subprocess
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1] / "deploy" / "server"
BACKUP = SERVER / "vs-backup.sh"
RESTORE = SERVER / "vs-restore.sh"

FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
args="$*"
case "$args" in
  *"pg_dump"*) printf 'PGDMP-fake-dump' ;;
  *"psql"*) echo "2 5 1" ;;
  *"pg_restore --list"*)
    cat >/dev/null; printf ';\n; Archive created\n215; 1259 16390 TABLE public jobs video\n' ;;
  *"pg_restore"*) cat >/dev/null ;;
  *"offsite_backup push-dump"*) echo '{"bytes": 1234, "stamp": "x"}' ;;
  *"offsite_backup sync-media"*) echo '{"uploaded": 3, "uploaded_bytes": 999, "skipped": 7}' ;;
  *"offsite_backup prune"*) echo '{"deleted": 0, "kept": 1}' ;;
  *"offsite_backup fetch-media"*) echo '{"restored": 0, "kept_local": 4, "dry_run": false}' ;;
  *"offsite_backup fetch "*)
    # The restore dir is bind-mounted at /restore; the test points FAKE_RESTORE_SRC at prepared files.
    cp "$FAKE_RESTORE_SRC"/* "$FAKE_RESTORE_DIR"/
    echo '{"stamp": "20261105T033000Z", "dump": "video_studio-20261105T033000Z.dump.gpg"}' ;;
esac
exit 0
"""

# Encrypt/decrypt are a plain copy; the scripts only care that gpg is called with the passphrase file.
FAKE_GPG = r"""#!/usr/bin/env bash
echo "gpg $*" >> "$CALLS"
out="" in=""
while [[ $# -gt 0 ]]; do
  case "$1" in -o|--output) out="$2"; shift 2 ;; --passphrase-file) shift 2 ;; -*) shift ;; *) in="$1"; shift ;; esac
done
cp "$in" "$out"
"""


def _env(tmp_path: Path, offsite_env: str | None = "default") -> dict:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("docker", FAKE_DOCKER), ("gpg", FAKE_GPG)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    if not any((Path(p) / "sha256sum").exists() for p in os.environ["PATH"].split(":")):
        (bin_dir / "sha256sum").write_text('#!/usr/bin/env bash\nexec shasum -a 256 "$@"\n')
        (bin_dir / "sha256sum").chmod(0o755)
    app = tmp_path / "app"
    app.mkdir(exist_ok=True)
    (app / "CURRENT_TAG").write_text("0.6.0\n")
    passphrase = tmp_path / "passphrase"
    passphrase.write_text("not-a-real-passphrase\n")
    env_file = tmp_path / "offsite.env"
    if offsite_env == "default":
        env_file.write_text(
            "VS_BACKUP_S3_BUCKET=vs-offsite\nVS_BACKUP_S3_ACCESS_KEY=AK\nVS_BACKUP_S3_SECRET_KEY=SK\n"
            f"VS_BACKUP_GPG_PASSPHRASE_FILE={passphrase}\n"
        )
    elif offsite_env is not None:
        env_file.write_text(offsite_env)
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CALLS": str(tmp_path / "calls.log"),
        "VS_APP_DIR": str(app),
        "VS_BACKUP_DIR": str(tmp_path / "backups"),
        "VS_TEXTFILE_DIR": str(tmp_path / "textfile"),
        "VS_BACKUP_OFFSITE_ENV": str(env_file),
    }


def _calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def _index(calls: list[str], needle: str) -> int:
    return next(i for i, c in enumerate(calls) if needle in c)


# --- vs-backup.sh ----------------------------------------------------------------------------------------------


def test_backup_uploads_encrypted_dump_and_media_after_the_dump(tmp_path):
    env = _env(tmp_path)
    proc = subprocess.run(["bash", str(BACKUP)], env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = _calls(tmp_path)
    dump, gpg = _index(calls, "pg_dump"), _index(calls, "gpg ")
    push, media, prune = (_index(calls, f"offsite_backup {c}") for c in ("push-dump", "sync-media", "prune"))
    assert dump < gpg < push < media < prune
    assert "--symmetric" in calls[gpg] and "--passphrase-file" in calls[gpg]
    # Credentials go to the container by name only; their values never appear on a command line.
    assert "-e VS_BACKUP_S3_SECRET_KEY" in calls[push] and "SK" not in calls[push].split()
    staged = list((tmp_path / "backups" / "offsite").glob("*.dump.gpg"))
    assert len(staged) == 1
    metric = (tmp_path / "textfile" / "vs_offsite_backup.prom").read_text()
    assert "vs_offsite_backup_last_success_timestamp_seconds " in metric
    assert "vs_offsite_backup_last_dump_bytes 1234" in metric
    assert "vs_offsite_backup_last_media_uploaded_bytes 999" in metric
    assert (tmp_path / "textfile" / "vs_backup.prom").exists()


def test_backup_without_offsite_config_keeps_local_dump_and_fails_clearly(tmp_path):
    env = _env(tmp_path, offsite_env=None)
    proc = subprocess.run(["bash", str(BACKUP)], env=env, capture_output=True, text=True)
    assert proc.returncode == 3
    assert "off-site backup is not configured" in proc.stdout + proc.stderr
    assert "offsite.env" in proc.stdout + proc.stderr
    calls = _calls(tmp_path)
    assert any("pg_dump" in c for c in calls)
    assert not any("offsite_backup" in c for c in calls)
    assert list((tmp_path / "backups").glob("video_studio-*.dump"))  # local dump kept
    assert (tmp_path / "textfile" / "vs_backup.prom").exists()
    assert not (tmp_path / "textfile" / "vs_offsite_backup.prom").exists()


def test_backup_with_partial_config_names_the_missing_variable(tmp_path):
    env = _env(tmp_path, offsite_env="VS_BACKUP_S3_BUCKET=vs-offsite\n")
    proc = subprocess.run(["bash", str(BACKUP)], env=env, capture_output=True, text=True)
    assert proc.returncode == 3
    out = proc.stdout + proc.stderr
    assert "VS_BACKUP_S3_ACCESS_KEY" in out and "VS_BACKUP_GPG_PASSPHRASE_FILE" in out


def test_backup_local_only_skips_offsite(tmp_path):
    env = {**_env(tmp_path, offsite_env=None), "VS_BACKUP_LOCAL_ONLY": "1"}
    proc = subprocess.run(["bash", str(BACKUP)], env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert not any("offsite_backup" in c or c.startswith("gpg") for c in _calls(tmp_path))


# --- vs-restore.sh ---------------------------------------------------------------------------------------------


def _restore_src(tmp_path: Path, tamper: bool = False) -> Path:
    import hashlib
    import json

    src = tmp_path / "src"
    src.mkdir()
    plain = b"PGDMP-fake-dump"
    (src / "video_studio-20261105T033000Z.dump.gpg").write_bytes(plain)  # fake gpg decrypt = copy
    manifest = {
        "stamp": "20261105T033000Z",
        "dump": "video_studio-20261105T033000Z.dump.gpg",
        "plain_sha256": hashlib.sha256(b"different" if tamper else plain).hexdigest(),
        "files": {"video_studio-20261105T033000Z.dump.gpg": {"sha256": hashlib.sha256(plain).hexdigest()}},
    }
    (src / "MANIFEST.json").write_text(json.dumps(manifest))
    return src


def _run_restore(tmp_path: Path, *args: str, tamper: bool = False, offsite_env="default"):
    env = _env(tmp_path, offsite_env=offsite_env)
    env["FAKE_RESTORE_SRC"] = str(_restore_src(tmp_path, tamper))
    env["VS_RESTORE_DIR"] = str(tmp_path / "restore")
    env["FAKE_RESTORE_DIR"] = str(tmp_path / "restore")
    return subprocess.run(["bash", str(RESTORE), *args], env=env, capture_output=True, text=True)


@pytest.mark.parametrize("mode", [["--dry-run"], []])
def test_restore_verify_modes_never_restore_into_a_database(tmp_path, mode):
    proc = _run_restore(tmp_path, "--from-offsite", "2026-11-05", *mode)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = _calls(tmp_path)
    restores = [c for c in calls if "pg_restore" in c]
    assert restores and all("--list" in c for c in restores)
    assert not any(" -d " in c or "--dbname" in c for c in restores)
    assert not any("compose" in c and ("stop" in c or "exec" in c) for c in calls)
    assert not any("fetch-media" in c and "--dry-run" not in c for c in calls)
    assert "verified" in proc.stdout
    if mode:
        assert "would run" in proc.stdout


def test_restore_apply_takes_a_safety_dump_before_restoring(tmp_path):
    proc = _run_restore(tmp_path, "--from-offsite", "20261105", "--apply", "--yes")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = _calls(tmp_path)
    safety, stop = _index(calls, "pg_dump"), _index(calls, " stop api worker")
    real = next(i for i, c in enumerate(calls) if "pg_restore" in c and "--list" not in c)
    assert safety < stop < real
    assert "-d video_studio" in calls[real]
    assert _index(calls, "fetch-media") > real


def test_restore_apply_needs_yes(tmp_path):
    proc = _run_restore(tmp_path, "--from-offsite", "20261105", "--apply")
    assert proc.returncode == 2
    assert "--yes" in proc.stderr
    assert not any("pg_restore" in c and "--list" not in c for c in _calls(tmp_path))


def test_restore_stops_on_plaintext_checksum_mismatch(tmp_path):
    proc = _run_restore(tmp_path, "--from-offsite", "20261105", "--apply", "--yes", tamper=True)
    assert proc.returncode == 5
    assert "checksum" in proc.stderr
    assert not any("pg_restore" in c for c in _calls(tmp_path))


def test_restore_without_config_fails_clearly(tmp_path):
    proc = _run_restore(tmp_path, "--from-offsite", "20261105", offsite_env=None)
    assert proc.returncode == 3
    assert "off-site backup is not configured" in proc.stderr
    assert _calls(tmp_path) == []


@pytest.mark.parametrize(
    "args", [[], ["--from-offsite"], ["--from-offsite", "20261105", "--dry-run", "--apply"], ["--bogus"]]
)
def test_restore_rejects_bad_arguments(tmp_path, args):
    proc = _run_restore(tmp_path, *args)
    assert proc.returncode == 2
    assert "usage" in proc.stderr
