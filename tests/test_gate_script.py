from __future__ import annotations

import json
import os
import subprocess
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
GATE_SCRIPT = REPO_ROOT / "scripts" / "gate.sh"
PYPROJECT_PATH = REPO_ROOT / "pyproject.toml"


def _write_executable(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _setup_gate_harness(tmp_path: Path) -> dict[str, Path]:
    origin_dir = tmp_path / "origin.git"
    repo_dir = tmp_path / "repo"
    bin_dir = tmp_path / "bin"
    log_dir = tmp_path / "logs"
    tmp_sub = tmp_path / "tmp"

    for d in (bin_dir, log_dir, tmp_sub):
        d.mkdir(parents=True, exist_ok=True)

    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin_dir)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(origin_dir), str(repo_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "checkout", "-B", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Connor O'Dea"], check=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "102129457+connorodea@users.noreply.github.com"],
        check=True,
    )

    (repo_dir / "web").mkdir(parents=True, exist_ok=True)
    (repo_dir / "web" / "package.json").write_text('{"name": "video-studio-web"}\n', encoding="utf-8")
    (repo_dir / "scripts").mkdir(parents=True, exist_ok=True)
    (repo_dir / "scripts" / "license_check.py").write_text("print('licenses ok')\n", encoding="utf-8")

    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", "chore: init synthetic gate repo"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "push", "-q", "-u", "origin", "main"], check=True)

    _write_executable(
        bin_dir / "uv",
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
cov_env = os.environ.get("COVERAGE_FILE", "")
log_file = Path(os.environ["FAKE_LOG_DIR"]) / "events.jsonl"
with log_file.open("a", encoding="utf-8") as fh:
    fh.write(
        json.dumps(
            {
                "tool": "uv",
                "args": args,
                "cwd": os.getcwd(),
                "coverage_file": cov_env,
            }
        )
        + "\\n"
    )

if args[:2] == ["run", "python"] and "scripts/license_check.py" in args:
    sys.stdout.write("0 disallowed packages\\n")
    sys.exit(0)

if args[:2] == ["run", "pytest"]:
    if cov_env:
        Path(cov_env).write_bytes(b"fake-coverage-sqlite")
    if os.environ.get("FAKE_PYTEST_FAIL") == "1":
        sys.stderr.write("FAIL Required test coverage of 70% not reached\\n")
        sys.exit(2)
    sys.exit(0)

sys.exit(0)
""",
    )

    _write_executable(
        bin_dir / "uvx",
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log_file = Path(os.environ["FAKE_LOG_DIR"]) / "events.jsonl"
with log_file.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"tool": "uvx", "args": args, "cwd": os.getcwd()}) + "\\n")
sys.exit(0)
""",
    )

    _write_executable(
        bin_dir / "pnpm",
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log_file = Path(os.environ["FAKE_LOG_DIR"]) / "events.jsonl"
with log_file.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"tool": "pnpm", "args": args, "cwd": os.getcwd()}) + "\\n")

fail_target = os.environ.get("FAKE_PNPM_FAIL_ON", "")
if fail_target and fail_target in args:
    sys.stderr.write(f"simulated pnpm failure on {fail_target}\\n")
    sys.exit(1)
sys.exit(0)
""",
    )

    for simple_tool in ("nc", "docker", "psql", "curl", "ffprobe"):
        _write_executable(
            bin_dir / simple_tool,
            f"""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log_file = Path(os.environ["FAKE_LOG_DIR"]) / "events.jsonl"
with log_file.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"tool": {simple_tool!r}, "args": args, "cwd": os.getcwd()}}) + "\\n")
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
log_file = Path(os.environ["FAKE_LOG_DIR"]) / "events.jsonl"
with log_file.open("a", encoding="utf-8") as fh:
    fh.write(
        json.dumps(
            {
                "tool": "gh",
                "args": args,
                "cwd": os.getcwd(),
                "has_github_token": has_github_token,
            }
        )
        + "\\n"
    )

if args[:2] == ["repo", "view"]:
    sys.stdout.write("connorodea/video-studio\\n")
    sys.exit(0)
sys.exit(0)
""",
    )

    return {
        "origin_dir": origin_dir,
        "repo_dir": repo_dir,
        "bin_dir": bin_dir,
        "log_dir": log_dir,
        "tmp_dir": tmp_sub,
    }


def _run_gate(
    paths: dict[str, Path],
    args: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    assert (paths["bin_dir"] / "uv").is_file(), "recursion safety guard: fake uv shim must exist"
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("VS_GATE_") or key == "COVERAGE_FILE":
            del env[key]
    env.update(
        {
            "PATH": f"{paths['bin_dir']}:{env.get('PATH', '')}",
            "FAKE_LOG_DIR": str(paths["log_dir"]),
            "TMPDIR": str(paths["tmp_dir"]),
            "VS_GATE_ROOT": str(paths["repo_dir"]),
            "VS_GATE_REMOTE": "0",
        }
    )
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(GATE_SCRIPT), *(args or [])],
        cwd=str(paths["repo_dir"]),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_pyproject_toml_configures_coverage_source_and_report() -> None:
    data = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    cov = data["tool"]["coverage"]
    assert cov["run"]["source"] == ["video_studio"]
    assert cov["report"]["skip_covered"] is True
    assert "if TYPE_CHECKING:" in cov["report"]["exclude_also"]
    assert "raise NotImplementedError" in cov["report"]["exclude_also"]


def test_local_gate_enforces_default_70_percent_coverage_and_cleans_default_coverage_file(tmp_path: Path) -> None:
    # 1. Default invocation enforces --cov-fail-under=70 and removes temporary COVERAGE_FILE
    paths = _setup_gate_harness(tmp_path / "default_ok")
    res = _run_gate(paths)
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert "GATE PASSED" in res.stdout

    events = _read_jsonl(paths["log_dir"] / "events.jsonl")
    uv_events = [e for e in events if e["tool"] == "uv"]
    assert all(Path(e["cwd"]).resolve() == paths["repo_dir"].resolve() for e in uv_events)

    pytest_event = next(e for e in uv_events if e["args"][:2] == ["run", "pytest"])
    assert pytest_event["args"] == [
        "run",
        "pytest",
        "-q",
        "--cov=video_studio",
        "--cov-report=term-missing:skip-covered",
        "--cov-fail-under=70",
    ]
    assert pytest_event["coverage_file"] != ""
    assert not Path(pytest_event["coverage_file"]).exists()
    assert not (paths["repo_dir"] / ".coverage").exists()

    # 2. Explicit COVERAGE_FILE env var is honored and preserved for caller inspection
    custom_paths = _setup_gate_harness(tmp_path / "custom_cov_file")
    custom_cov = tmp_path / "caller-specified.coverage"
    res_custom = _run_gate(custom_paths, extra_env={"COVERAGE_FILE": str(custom_cov)})
    assert res_custom.returncode == 0, res_custom.stderr
    assert custom_cov.is_file()

    # 3. Failing coverage threshold fails gate.sh cleanly
    fail_paths = _setup_gate_harness(tmp_path / "cov_fail")
    res_fail = _run_gate(fail_paths, extra_env={"FAKE_PYTEST_FAIL": "1"})
    assert res_fail.returncode != 0
    assert "GATE PASSED" not in res_fail.stdout


def test_local_gate_respects_custom_vs_gate_cov_min_and_rejects_invalid_cov_min(tmp_path: Path) -> None:
    paths = _setup_gate_harness(tmp_path / "cov_85")
    res = _run_gate(paths, ["--post-status"], {"VS_GATE_COV_MIN": "85", "GITHUB_TOKEN": "do-not-leak"})
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"

    events = _read_jsonl(paths["log_dir"] / "events.jsonl")
    pytest_event = next(e for e in events if e["tool"] == "uv" and e["args"][:2] == ["run", "pytest"])
    assert "--cov-fail-under=85" in pytest_event["args"]

    gh_api = next(e for e in events if e["tool"] == "gh" and e["args"][:1] == ["api"])
    assert gh_api["has_github_token"] is False
    assert any("cov>=85%" in a for a in gh_api["args"])

    # Invalid VS_GATE_COV_MIN fails upfront with exit 2
    bad_paths = _setup_gate_harness(tmp_path / "cov_bad")
    res_bad = _run_gate(bad_paths, extra_env={"VS_GATE_COV_MIN": "not-a-number"})
    assert res_bad.returncode == 2
    assert _read_jsonl(bad_paths["log_dir"] / "events.jsonl") == []


def test_web_flag_runs_unit_tests_between_typecheck_and_build_and_aborts_on_unit_failure(tmp_path: Path) -> None:
    # 1. Happy path order: install -> lint -> typecheck -> test:unit -> build
    ok_paths = _setup_gate_harness(tmp_path / "web_ok")
    res_ok = _run_gate(ok_paths, ["--web"])
    assert res_ok.returncode == 0, f"stdout={res_ok.stdout}\nstderr={res_ok.stderr}"

    pnpm_calls = [e for e in _read_jsonl(ok_paths["log_dir"] / "events.jsonl") if e["tool"] == "pnpm"]
    assert all(Path(e["cwd"]).resolve() == (ok_paths["repo_dir"] / "web").resolve() for e in pnpm_calls)
    assert [e["args"] for e in pnpm_calls] == [
        ["install", "--frozen-lockfile", "--silent"],
        ["-s", "lint"],
        ["-s", "typecheck"],
        ["-s", "test:unit"],
        ["-s", "build"],
    ]

    # 2. Unit test failure stops before build
    fail_paths = _setup_gate_harness(tmp_path / "web_unit_fail")
    res_fail = _run_gate(fail_paths, ["--web"], {"FAKE_PNPM_FAIL_ON": "test:unit"})
    assert res_fail.returncode != 0
    fail_pnpm = [e["args"] for e in _read_jsonl(fail_paths["log_dir"] / "events.jsonl") if e["tool"] == "pnpm"]
    assert fail_pnpm == [
        ["install", "--frozen-lockfile", "--silent"],
        ["-s", "lint"],
        ["-s", "typecheck"],
        ["-s", "test:unit"],
    ]


def test_e2e_flag_standalone_and_combined_with_web_and_post_status(tmp_path: Path) -> None:
    # 1. Standalone --e2e installs frozen lockfile then runs pnpm -s e2e
    solo_paths = _setup_gate_harness(tmp_path / "e2e_solo")
    res_solo = _run_gate(solo_paths, ["--e2e"])
    assert res_solo.returncode == 0, f"stdout={res_solo.stdout}\nstderr={res_solo.stderr}"
    solo_pnpm = [e["args"] for e in _read_jsonl(solo_paths["log_dir"] / "events.jsonl") if e["tool"] == "pnpm"]
    assert solo_pnpm == [
        ["install", "--frozen-lockfile", "--silent"],
        ["-s", "e2e"],
    ]

    # 2. Combined --web --e2e --post-status installs once and records web+unit + web-e2e in status
    combo_paths = _setup_gate_harness(tmp_path / "web_and_e2e")
    res_combo = _run_gate(combo_paths, ["--web", "--e2e", "--post-status"], {"GITHUB_TOKEN": "do-not-leak"})
    assert res_combo.returncode == 0, f"stdout={res_combo.stdout}\nstderr={res_combo.stderr}"

    events = _read_jsonl(combo_paths["log_dir"] / "events.jsonl")
    combo_pnpm = [e["args"] for e in events if e["tool"] == "pnpm"]
    assert combo_pnpm == [
        ["install", "--frozen-lockfile", "--silent"],
        ["-s", "lint"],
        ["-s", "typecheck"],
        ["-s", "test:unit"],
        ["-s", "build"],
        ["-s", "e2e"],
    ]
    gh_api = next(e for e in events if e["tool"] == "gh" and e["args"][:1] == ["api"])
    assert gh_api["has_github_token"] is False
    desc_arg = next(a for a in gh_api["args"] if a.startswith("description="))
    assert "web+unit" in desc_arg
    assert "web-e2e" in desc_arg


def test_remote_modal_gate_passes_require_clean_on_post_status(tmp_path: Path) -> None:
    paths = _setup_gate_harness(tmp_path)
    res = _run_gate(paths, ["--remote", "--post-status"], {"VS_GATE_REMOTE": "1", "GITHUB_TOKEN": "do-not-leak"})
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"

    events = _read_jsonl(paths["log_dir"] / "events.jsonl")
    uvx_event = next(e for e in events if e["tool"] == "uvx")
    assert "--require-clean" in uvx_event["args"]
    assert not any(e["tool"] == "uv" and e["args"][:2] == ["run", "pytest"] for e in events)

    gh_api = next(e for e in events if e["tool"] == "gh" and e["args"][:1] == ["api"])
    assert gh_api["has_github_token"] is False
    desc_arg = next(a for a in gh_api["args"] if a.startswith("description="))
    assert "(modal)" in desc_arg


def test_unknown_cli_flag_fails_fast_with_exit_2(tmp_path: Path) -> None:
    for bad_flag in ("--skip-tests", "--bogus"):
        paths = _setup_gate_harness(tmp_path / bad_flag.lstrip("-"))
        res = _run_gate(paths, [bad_flag])
        assert res.returncode == 2
        assert bad_flag in res.stderr
        assert _read_jsonl(paths["log_dir"] / "events.jsonl") == []
