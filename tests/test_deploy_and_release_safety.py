from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
VS_DEPLOY_SCRIPT = REPO_ROOT / "deploy" / "server" / "vs-deploy.sh"
RELEASE_SCRIPT = REPO_ROOT / "scripts" / "release.sh"


def _write_executable(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _setup_deploy_harness(
    tmp_path: Path, *, previous_tag: str | None = "0.5.9", initial_rev: str = "0032"
) -> dict[str, Path]:
    app_dir = tmp_path / "app"
    bin_dir = tmp_path / "bin"
    state_dir = tmp_path / "state"
    log_dir = tmp_path / "logs"

    for d in (app_dir, bin_dir, state_dir, log_dir):
        d.mkdir(parents=True, exist_ok=True)

    (app_dir / "compose.prod.yaml").write_text("name: video-studio\nservices: {}\n", encoding="utf-8")
    if previous_tag is not None:
        (app_dir / "CURRENT_TAG").write_text(f"{previous_tag}\n", encoding="utf-8")
        (app_dir / f"compose.prod.{previous_tag}.yaml").write_text("name: video-studio-prev\n", encoding="utf-8")

    (state_dir / "db_rev.txt").write_text(initial_rev, encoding="utf-8")
    (state_dir / "active_tag.txt").write_text(previous_tag or "", encoding="utf-8")

    _write_executable(
        app_dir / "vs-backup.sh",
        """#!/usr/bin/env bash
set -euo pipefail
python3 -c '
import json, os
from pathlib import Path
p = Path(os.environ["FAKE_LOG_DIR"]) / "events.jsonl"
with p.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"tool": "vs-backup.sh"}) + "\\n")
'
""",
    )

    _write_executable(
        bin_dir / "flock",
        """#!/usr/bin/env python3
import fcntl
import sys

args = sys.argv[1:]
nonblock = "-n" in args
fd = int(args[-1])
flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblock else 0)
try:
    fcntl.flock(fd, flags)
except BlockingIOError:
    sys.exit(1)
sys.exit(0)
""",
    )

    _write_executable(
        bin_dir / "docker",
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
state_dir = Path(os.environ["FAKE_STATE_DIR"])
log_dir = Path(os.environ["FAKE_LOG_DIR"])
image_tag = os.environ.get("VS_IMAGE_TAG", "")

with (log_dir / "events.jsonl").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"tool": "docker", "tag": image_tag, "args": args}) + "\\n")

if args[:2] == ["image", "inspect"]:
    missing = set(filter(None, os.environ.get("FAKE_MISSING_IMAGES", "").split(",")))
    if args[2] in missing:
        sys.exit(1)
    sys.exit(0)

if args[:2] == ["inspect", "-f"]:
    active = (state_dir / "active_tag.txt").read_text(encoding="utf-8").strip()
    bad_worker_tag = os.environ.get("FAKE_UNHEALTHY_WORKER_TAG", "")
    if bad_worker_tag and active == bad_worker_tag:
        sys.stdout.write("false 2\\n")
    else:
        sys.stdout.write("true 0\\n")
    sys.exit(0)

if args[:1] == ["compose"]:
    # Strip `compose -f <file>` and optional `--profile <p>`
    idx = 1
    compose_file = ""
    profile = ""
    while idx < len(args):
        if args[idx] == "-f":
            compose_file = args[idx + 1]
            idx += 2
        elif args[idx] == "--profile":
            profile = args[idx + 1]
            idx += 2
        else:
            break
    sub = args[idx:]

    if sub[:2] == ["exec", "-T"] and "psql" in sub:
        rev = (state_dir / "db_rev.txt").read_text(encoding="utf-8").strip()
        sys.stdout.write(rev + "\\n")
        sys.exit(0)

    if sub[:3] == ["run", "--rm", "migrate"]:
        extra = sub[3:]
        if not extra:
            # Upgrade head
            target_rev = os.environ.get("FAKE_MIGRATE_TARGET_REV", "0033")
            (state_dir / "db_rev.txt").write_text(target_rev, encoding="utf-8")
            if os.environ.get("FAKE_MIGRATE_FAIL") == "1":
                sys.stderr.write("simulated alembic upgrade failure\\n")
                sys.exit(1)
            sys.exit(0)
        if extra[:2] == ["alembic", "downgrade"]:
            target_rev = extra[2]
            if os.environ.get("FAKE_DOWNGRADE_ONLY_IN_TAG") and image_tag != os.environ["FAKE_DOWNGRADE_ONLY_IN_TAG"]:
                sys.stderr.write(f"Can't locate revision identified by current head in image {image_tag}\\n")
                sys.exit(1)
            if os.environ.get("FAKE_DOWNGRADE_FAIL") == "1":
                sys.stderr.write("simulated alembic downgrade failure\\n")
                sys.exit(1)
            after = os.environ.get("FAKE_DOWNGRADE_RESULT_REV", target_rev)
            (state_dir / "db_rev.txt").write_text(after, encoding="utf-8")
            sys.exit(0)

    if sub[:2] == ["up", "-d"]:
        if "api" in sub:
            (state_dir / "active_tag.txt").write_text(image_tag, encoding="utf-8")
        sys.exit(0)

    if sub[:1] == ["stop"]:
        sys.exit(0)

sys.stderr.write(f"Unhandled fake docker args: {args!r}\\n")
sys.exit(2)
""",
    )

    _write_executable(
        bin_dir / "curl",
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
state_dir = Path(os.environ["FAKE_STATE_DIR"])
log_dir = Path(os.environ["FAKE_LOG_DIR"])
active = (state_dir / "active_tag.txt").read_text(encoding="utf-8").strip()

with (log_dir / "events.jsonl").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"tool": "curl", "active_tag": active, "args": args}) + "\\n")

url = args[-1]
unhealthy_tag = os.environ.get("FAKE_UNHEALTHY_TAG", "")
is_unhealthy = bool(unhealthy_tag and active == unhealthy_tag)

if "-w" in args:
    code = "500" if is_unhealthy else "307"
    sys.stdout.write(code)
    sys.exit(0)

if is_unhealthy:
    sys.stderr.write(f"curl simulated 500 for {url} on tag {active}\\n")
    sys.exit(22)

sys.exit(0)
""",
    )

    return {
        "app_dir": app_dir,
        "bin_dir": bin_dir,
        "state_dir": state_dir,
        "log_dir": log_dir,
    }


def _run_deploy(
    paths: dict[str, Path],
    tag: str = "0.6.0",
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for k in list(env):
        if k.startswith("VS_DEPLOY_"):
            del env[k]
    env.update(
        {
            "PATH": f"{paths['bin_dir']}:{env.get('PATH', '')}",
            "FAKE_STATE_DIR": str(paths["state_dir"]),
            "FAKE_LOG_DIR": str(paths["log_dir"]),
            "VS_DEPLOY_APP_DIR": str(paths["app_dir"]),
            "VS_DEPLOY_HEALTH_TIMEOUT_S": "1",
            "VS_DEPLOY_HEALTH_POLL_INTERVAL_S": "0.05",
            "VS_DEPLOY_API_READY_URL": "http://127.0.0.1:18080/ready",
            "VS_DEPLOY_WEB_URL": "http://127.0.0.1:13100/",
            "VS_DEPLOY_WORKER_CONTAINER": "video-studio-worker-test-1",
        }
    )
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(VS_DEPLOY_SCRIPT), tag],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _setup_release_harness(tmp_path: Path, *, version: str = "0.6.0") -> dict[str, Path]:
    origin_dir = tmp_path / "origin.git"
    repo_dir = tmp_path / "repo"
    bin_dir = tmp_path / "bin"
    log_dir = tmp_path / "logs"

    bin_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin_dir)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(origin_dir), str(repo_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "checkout", "-B", "main"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Connor O'Dea"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "102129457+connorodea@users.noreply.github.com"],
        check=True,
    )

    (repo_dir / "pyproject.toml").write_text(
        f'[project]\nname = "video-studio"\nversion = "{version}"\n', encoding="utf-8"
    )
    (repo_dir / "src" / "video_studio").mkdir(parents=True, exist_ok=True)
    (repo_dir / "src" / "video_studio" / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    (repo_dir / "deploy" / "server").mkdir(parents=True, exist_ok=True)
    (repo_dir / "deploy" / "server" / "compose.prod.yaml").write_text("services: {}\n", encoding="utf-8")
    (repo_dir / "deploy" / "server" / "vs-deploy.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    (repo_dir / "web").mkdir(parents=True, exist_ok=True)

    _write_executable(
        repo_dir / "scripts" / "gate.sh",
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

log_file = Path(os.environ["FAKE_LOG_DIR"]) / "release_events.jsonl"
with log_file.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"tool": "gate.sh", "args": sys.argv[1:]}) + "\\n")

if os.environ.get("FAKE_GATE_FAIL") == "1":
    sys.stderr.write("simulated gate failure\\n")
    sys.exit(1)
sys.exit(0)
""",
    )

    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", f"chore: release {version}"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "push", "-q", "-u", "origin", "main"], check=True)

    for tool in ("docker", "ssh", "scp", "curl"):
        _write_executable(
            bin_dir / tool,
            f"""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log_file = Path(os.environ["FAKE_LOG_DIR"]) / "release_events.jsonl"
with log_file.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"tool": {tool!r}, "args": args}}) + "\\n")

if {tool!r} == "docker" and args[:1] == ["save"]:
    sys.stdout.buffer.write(b"fake-image-tar-stream")
if {tool!r} == "ssh" and "docker load" in " ".join(args):
    sys.stdin.buffer.read()
sys.exit(0)
""",
        )

    _write_executable(
        bin_dir / "gh",
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
has_github_token = "GITHUB_TOKEN" in os.environ
log_file = Path(os.environ["FAKE_LOG_DIR"]) / "release_events.jsonl"
with log_file.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"tool": "gh", "args": args, "has_github_token": has_github_token}) + "\\n")

if args[:1] == ["api"]:
    if os.environ.get("FAKE_GH_API_FAIL") == "1":
        sys.stderr.write("gh api transport error\\n")
        sys.exit(1)
    sys.stdout.write(os.environ.get("FAKE_GH_STATUS_JSON", '{"statuses": []}'))
    sys.exit(0)

sys.exit(0)
""",
    )

    head_sha = subprocess.check_output(["git", "-C", str(repo_dir), "rev-parse", "HEAD"], text=True).strip()
    return {
        "origin_dir": origin_dir,
        "repo_dir": repo_dir,
        "bin_dir": bin_dir,
        "log_dir": log_dir,
        "head_sha": Path(head_sha),
    }


def _run_release(
    paths: dict[str, Path],
    args: list[str],
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{paths['bin_dir']}:{env.get('PATH', '')}",
            "FAKE_LOG_DIR": str(paths["log_dir"]),
            "VS_RELEASE_ROOT": str(paths["repo_dir"]),
            "VS_REMOTE_DIR": str(paths["repo_dir"].parent / "fake-remote-video-studio"),
            "VS_SSH_HOST": "fake-ssh-host",
            "VS_SERVER_URL": "http://127.0.0.1:19999",
            "VS_SOURCE_REPO": "connorodea/video-studio",
        }
    )
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(RELEASE_SCRIPT), *args],
        cwd=str(paths["repo_dir"]),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_vs_deploy_happy_path_runs_backup_migrate_health_and_records_tag(tmp_path: Path) -> None:
    paths = _setup_deploy_harness(tmp_path, previous_tag="0.5.9", initial_rev="0032")

    res = _run_deploy(paths, "0.6.0")
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert "deployed 0.6.0" in res.stdout
    assert (paths["app_dir"] / "CURRENT_TAG").read_text(encoding="utf-8").strip() == "0.6.0"
    assert (paths["app_dir"] / "compose.prod.0.6.0.yaml").is_file()
    assert (paths["state_dir"] / "db_rev.txt").read_text(encoding="utf-8").strip() == "0033"

    events = _read_jsonl(paths["log_dir"] / "events.jsonl")
    tools = [e["tool"] for e in events]
    assert "vs-backup.sh" in tools
    backup_idx = tools.index("vs-backup.sh")
    migrate_idx = next(
        i
        for i, e in enumerate(events)
        if e["tool"] == "docker" and e.get("args", [])[-3:] == ["run", "--rm", "migrate"]
    )
    assert backup_idx < migrate_idx

    curl_urls = [e["args"][-1] for e in events if e["tool"] == "curl"]
    assert "http://127.0.0.1:18080/ready" in curl_urls
    assert "http://127.0.0.1:13100/login" in curl_urls
    assert "http://127.0.0.1:13100/" in curl_urls


def test_vs_deploy_health_failure_after_migration_downgrades_schema_with_new_tag_then_restores_previous(
    tmp_path: Path,
) -> None:
    paths = _setup_deploy_harness(tmp_path, previous_tag="0.5.9", initial_rev="0032")

    res = _run_deploy(
        paths,
        "0.6.0",
        {
            "FAKE_UNHEALTHY_TAG": "0.6.0",
            # Prove downgrade MUST run using 0.6.0's image (0.5.9 lacks 0033's migration file!)
            "FAKE_DOWNGRADE_ONLY_IN_TAG": "0.6.0",
        },
    )
    assert res.returncode == 1
    assert "rolling back schema from 0033 to 0032" in res.stdout
    assert "rolled back to 0.5.9" in res.stdout
    assert (paths["app_dir"] / "CURRENT_TAG").read_text(encoding="utf-8").strip() == "0.5.9"
    assert (paths["state_dir"] / "db_rev.txt").read_text(encoding="utf-8").strip() == "0032"
    assert (paths["state_dir"] / "active_tag.txt").read_text(encoding="utf-8").strip() == "0.5.9"

    docker_events = [e for e in _read_jsonl(paths["log_dir"] / "events.jsonl") if e["tool"] == "docker"]
    stop_idx = next(
        i for i, e in enumerate(docker_events) if e["tag"] == "0.6.0" and e["args"][-3:] == ["stop", "api", "worker"]
    )
    downgrade_idx = next(
        i
        for i, e in enumerate(docker_events)
        if e["tag"] == "0.6.0" and e["args"][-3:] == ["alembic", "downgrade", "0032"]
    )
    restore_prev_idx = next(
        i for i, e in enumerate(docker_events) if e["tag"] == "0.5.9" and e["args"][-3:] == ["api", "worker", "web"]
    )
    assert stop_idx < downgrade_idx < restore_prev_idx


def test_vs_deploy_migration_failure_after_partial_advance_downgrades_schema_and_restores_previous(
    tmp_path: Path,
) -> None:
    paths = _setup_deploy_harness(tmp_path, previous_tag="0.5.9", initial_rev="0032")

    res = _run_deploy(
        paths,
        "0.6.0",
        {
            "FAKE_MIGRATE_TARGET_REV": "0033",
            "FAKE_MIGRATE_FAIL": "1",
            "FAKE_DOWNGRADE_ONLY_IN_TAG": "0.6.0",
        },
    )
    assert res.returncode == 1
    assert "migration failed for 0.6.0" in res.stdout
    assert "rolling back schema from 0033 to 0032" in res.stdout
    assert "rolled back to 0.5.9" in res.stdout
    assert (paths["app_dir"] / "CURRENT_TAG").read_text(encoding="utf-8").strip() == "0.5.9"
    assert (paths["state_dir"] / "db_rev.txt").read_text(encoding="utf-8").strip() == "0032"

    docker_events = [e for e in _read_jsonl(paths["log_dir"] / "events.jsonl") if e["tool"] == "docker"]
    # 0.6.0 api/worker/web should never be started when migration itself failed
    assert not any(e["tag"] == "0.6.0" and e["args"][-3:] == ["api", "worker", "web"] for e in docker_events)
    assert any(e["tag"] == "0.6.0" and e["args"][-3:] == ["alembic", "downgrade", "0032"] for e in docker_events)
    assert any(e["tag"] == "0.5.9" and e["args"][-3:] == ["api", "worker", "web"] for e in docker_events)


def test_vs_deploy_rollback_without_schema_change_skips_downgrade(tmp_path: Path) -> None:
    paths = _setup_deploy_harness(tmp_path, previous_tag="0.5.9", initial_rev="0032")

    res = _run_deploy(
        paths,
        "0.6.0",
        {
            "FAKE_MIGRATE_TARGET_REV": "0032",
            "FAKE_UNHEALTHY_TAG": "0.6.0",
        },
    )
    assert res.returncode == 1
    assert "rolled back to 0.5.9" in res.stdout

    docker_events = [e for e in _read_jsonl(paths["log_dir"] / "events.jsonl") if e["tool"] == "docker"]
    assert not any("downgrade" in e["args"] for e in docker_events)
    assert any(e["tag"] == "0.5.9" and e["args"][-3:] == ["api", "worker", "web"] for e in docker_events)


def test_vs_deploy_downgrade_failure_or_mismatch_aborts_without_starting_previous_and_skip_flag_overrides(
    tmp_path: Path,
) -> None:
    # 1. Downgrade leaves schema at 0033 -> must abort before starting 0.5.9 against mismatched schema
    mismatch_paths = _setup_deploy_harness(tmp_path / "mismatch", previous_tag="0.5.9", initial_rev="0032")
    res_mismatch = _run_deploy(
        mismatch_paths,
        "0.6.0",
        {
            "FAKE_UNHEALTHY_TAG": "0.6.0",
            "FAKE_DOWNGRADE_RESULT_REV": "0033",
        },
    )
    assert res_mismatch.returncode == 1
    assert "schema rollback failed" in res_mismatch.stdout + res_mismatch.stderr
    mismatch_docker = [e for e in _read_jsonl(mismatch_paths["log_dir"] / "events.jsonl") if e["tool"] == "docker"]
    assert not any(e["tag"] == "0.5.9" and e["args"][-3:] == ["api", "worker", "web"] for e in mismatch_docker)

    # 2. Explicit escape hatch VS_DEPLOY_SKIP_SCHEMA_ROLLBACK=1 skips downgrade and restores previous
    skip_paths = _setup_deploy_harness(tmp_path / "skip_escape", previous_tag="0.5.9", initial_rev="0032")
    res_skip = _run_deploy(
        skip_paths,
        "0.6.0",
        {
            "FAKE_UNHEALTHY_TAG": "0.6.0",
            "VS_DEPLOY_SKIP_SCHEMA_ROLLBACK": "1",
        },
    )
    assert res_skip.returncode == 1
    assert "rolled back to 0.5.9" in res_skip.stdout
    skip_docker = [e for e in _read_jsonl(skip_paths["log_dir"] / "events.jsonl") if e["tool"] == "docker"]
    assert not any("downgrade" in e["args"] for e in skip_docker)
    assert any(e["tag"] == "0.5.9" and e["args"][-3:] == ["api", "worker", "web"] for e in skip_docker)


def test_release_refuses_skip_gate_flag_immediately(tmp_path: Path) -> None:
    paths = _setup_release_harness(tmp_path)

    res = _run_release(paths, ["0.6.0", "--server-only", "--skip-gate"])
    assert res.returncode == 2
    assert "--skip-gate" in res.stderr
    assert "--reuse-verified-gate" in res.stderr
    assert _read_jsonl(paths["log_dir"] / "release_events.jsonl") == []

    tags = subprocess.check_output(["git", "-C", str(paths["repo_dir"]), "tag"], text=True).strip()
    assert tags == ""


def test_release_default_runs_gate_web_before_releasing(tmp_path: Path) -> None:
    # 1. Default run invokes gate.sh --web first, then builds/ships/tags
    ok_paths = _setup_release_harness(tmp_path / "ok")
    res_ok = _run_release(ok_paths, ["0.6.0", "--server-only"])
    assert res_ok.returncode == 0, f"stdout={res_ok.stdout}\nstderr={res_ok.stderr}"

    events = _read_jsonl(ok_paths["log_dir"] / "release_events.jsonl")
    assert events[0] == {"tool": "gate.sh", "args": ["--web"]}
    assert any(e["tool"] == "docker" for e in events[1:])
    remote_tags = subprocess.check_output(["git", "-C", str(ok_paths["origin_dir"]), "tag"], text=True).splitlines()
    assert "v0.6.0" in remote_tags

    # 2. Failing gate.sh aborts before any docker/ssh/tag side effects
    fail_paths = _setup_release_harness(tmp_path / "gate_fail")
    res_fail = _run_release(fail_paths, ["0.6.0", "--server-only"], {"FAKE_GATE_FAIL": "1"})
    assert res_fail.returncode != 0
    fail_events = _read_jsonl(fail_paths["log_dir"] / "release_events.jsonl")
    assert fail_events == [{"tool": "gate.sh", "args": ["--web"]}]
    assert subprocess.check_output(["git", "-C", str(fail_paths["origin_dir"]), "tag"], text=True).strip() == ""


def test_release_reuse_verified_gate_rejects_missing_pending_failed_or_error_status(tmp_path: Path) -> None:
    cases = [
        ("gh_api_fail", {"FAKE_GH_API_FAIL": "1"}),
        ("empty_statuses", {"FAKE_GH_STATUS_JSON": '{"statuses": []}'}),
        ("other_context_only", {"FAKE_GH_STATUS_JSON": '{"statuses": [{"context": "lint", "state": "success"}]}'}),
        ("pending_gate", {"FAKE_GH_STATUS_JSON": '{"statuses": [{"context": "local-gate", "state": "pending"}]}'}),
        (
            "superseded_by_failure",
            {
                "FAKE_GH_STATUS_JSON": json.dumps(
                    {
                        "statuses": [
                            {"context": "local-gate", "state": "failure"},
                            {"context": "local-gate", "state": "success"},
                        ]
                    }
                )
            },
        ),
    ]
    for name, case_env in cases:
        paths = _setup_release_harness(tmp_path / name)
        res = _run_release(
            paths,
            ["0.6.0", "--reuse-verified-gate", "--server-only"],
            {"GITHUB_TOKEN": "must-not-leak", **case_env},
        )
        assert res.returncode == 1, f"case {name} unexpectedly returned {res.returncode}: {res.stderr}"
        events = _read_jsonl(paths["log_dir"] / "release_events.jsonl")
        assert [e["tool"] for e in events] == ["gh"], f"case {name} ran unexpected tools: {events}"
        assert events[0]["has_github_token"] is False
        assert subprocess.check_output(["git", "-C", str(paths["origin_dir"]), "tag"], text=True).strip() == ""


def test_release_reuse_verified_gate_succeeds_when_head_local_gate_is_success_and_unsets_github_token(
    tmp_path: Path,
) -> None:
    paths = _setup_release_harness(tmp_path)
    head_sha = str(paths["head_sha"])

    status_payload = json.dumps(
        {
            "sha": head_sha,
            "state": "success",
            "statuses": [
                {
                    "context": "local-gate",
                    "state": "success",
                    "description": "lint format licenses migrations tests web",
                }
            ],
        }
    )
    res = _run_release(
        paths,
        ["0.6.0", "--reuse-verified-gate", "--server-only"],
        {
            "GITHUB_TOKEN": "must-be-unset-before-gh-api",
            "FAKE_GH_STATUS_JSON": status_payload,
        },
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"

    events = _read_jsonl(paths["log_dir"] / "release_events.jsonl")
    assert not any(e["tool"] == "gate.sh" for e in events)
    gh_event = events[0]
    assert gh_event["tool"] == "gh"
    assert gh_event["has_github_token"] is False
    assert gh_event["args"] == ["api", f"repos/connorodea/video-studio/commits/{head_sha}/status"]

    remote_tags = subprocess.check_output(["git", "-C", str(paths["origin_dir"]), "tag"], text=True).splitlines()
    assert "v0.6.0" in remote_tags
