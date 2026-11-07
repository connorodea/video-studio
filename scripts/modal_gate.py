"""Run the gate's migration check and test suite on Modal instead of this machine.

scripts/gate.sh calls this with --remote, or by itself when the machine is overloaded. Lint, format and the
license check stay local (they take seconds); the test suite is split into shards, and each shard runs in its
own container with a private Postgres, so no shard shares a database or a port with another.

Usage: uvx --from modal==1.4.3 modal run scripts/modal_gate.py [--shards 8]
No secrets are sent: the suite runs on the deterministic script and procedural media providers.
"""

import pathlib
import subprocess
import sys

import modal

ROOT = pathlib.Path(__file__).resolve().parent.parent
PG_PORT = "55432"
DB_URL = f"postgresql+psycopg://video:video@localhost:{PG_PORT}/video_studio_test"

image = (
    modal.Image.debian_slim(python_version="3.13")
    .apt_install("ffmpeg", "espeak-ng", "postgresql", "git")
    .pip_install("uv==0.11.7")
    .env(
        {
            "UV_PROJECT_ENVIRONMENT": "/opt/venv",
            "UV_LINK_MODE": "copy",
            "PATH": "/opt/venv/bin:/usr/local/bin:/usr/bin:/bin",
        }
    )
    # Dependencies are a cached layer keyed on the lock file; only the project itself installs per run.
    .add_local_file(ROOT / "pyproject.toml", "/deps/pyproject.toml", copy=True)
    .add_local_file(ROOT / "uv.lock", "/deps/uv.lock", copy=True)
    .run_commands("cd /deps && uv sync --frozen --all-extras --no-install-project")
    .add_local_dir(
        ROOT,
        "/app",
        ignore=[
            ".git",
            "**/.venv",
            "**/.env",
            "**/node_modules",
            "web/.next",
            "var",
            "**/__pycache__",
            ".pytest_cache",
            ".ruff_cache",
            "*.zip",
        ],
    )
)
app = modal.App("video-studio-gate", image=image)


def _start_postgres() -> None:
    pg_bin = next(pathlib.Path("/usr/lib/postgresql").glob("*/bin"))
    data = "/tmp/pgdata"  # noqa: S108 - throwaway container
    run = lambda cmd: subprocess.run(["su", "postgres", "-c", cmd], check=True, capture_output=True)  # noqa: E731
    subprocess.run(["install", "-d", "-o", "postgres", data, "/var/run/postgresql"], check=True)
    run(f"{pg_bin}/initdb -D {data} -A trust -U postgres")
    run(f"{pg_bin}/pg_ctl -D {data} -o '-p {PG_PORT} -c fsync=off -c timezone=UTC' -w start")
    run(f"psql -p {PG_PORT} -c \"CREATE ROLE video LOGIN SUPERUSER PASSWORD 'video'\"")
    run(f"psql -p {PG_PORT} -c 'CREATE DATABASE video_studio OWNER video'")


@app.function(cpu=4, memory=8192, timeout=3600)
def run_shard(index: int, files: list[str], check_migrations: bool) -> tuple[int, int, str]:
    _start_postgres()
    env = {"VS_TEST_DATABASE_URL": DB_URL, "TZ": "UTC", "PATH": "/opt/venv/bin:/usr/local/bin:/usr/bin:/bin"}
    sh = lambda cmd, **kw: subprocess.run(cmd, cwd="/app", env=env, capture_output=True, text=True, **kw)  # noqa: E731
    out = sh(["uv", "sync", "--frozen", "--all-extras", "-q"])
    if out.returncode:
        return index, out.returncode, "uv sync failed:\n" + out.stderr[-4000:]
    log = ""
    if check_migrations:
        mig_env = {**env, "VS_DATABASE_URL": DB_URL.replace("video_studio_test", "video_studio")}
        for cmd in (["alembic", "upgrade", "head"], ["alembic", "check"]):
            m = subprocess.run(
                ["uv", "run", "--no-sync", *cmd], cwd="/app", env=mig_env, capture_output=True, text=True
            )
            if m.returncode:
                return index, m.returncode, f"{' '.join(cmd)} failed:\n{(m.stdout + m.stderr)[-4000:]}"
        log += "migrations ok\n"
    t = sh(["uv", "run", "--no-sync", "pytest", "-q", "-p", "no:cacheprovider", *files])
    return index, t.returncode, log + (t.stdout + t.stderr)[-6000:]


@app.local_entrypoint()
def main(shards: int = 8) -> None:
    files = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "tests").glob("test_*.py"))
    groups = [files[i::shards] for i in range(shards)]
    failed = 0
    for index, rc, log in run_shard.starmap((i, g, i == 0) for i, g in enumerate(groups) if g):
        last = log.strip().splitlines()[-1] if log.strip() else "(no output)"
        print(f"== shard {index}: {'ok' if rc == 0 else f'FAILED (exit {rc})'}  {last}")
        if rc:
            failed += 1
            print(log)
    if failed:
        print(f"MODAL GATE FAILED: {failed} of {shards} shards")
        sys.exit(1)
    print("MODAL GATE PASSED")
