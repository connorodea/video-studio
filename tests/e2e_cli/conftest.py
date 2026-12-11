"""Real end-to-end CLI test fixtures: live FastAPI uvicorn server + Postgres :55432 + offline providers.

Every test in `tests/e2e_cli/` invokes the installed `video-studio` executable as a subprocess against the real
FastAPI application with zero HTTP mocks.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

_STRIPPED_CLI_ENV_VARS = frozenset(
    {
        "VS_API_KEY",
        "VS_API_URL",
        "VS_CLI_CONFIG",
        "VS_DATABASE_URL",
        "VS_SIGNING_SECRET",
        "VS_DATA_DIR",
        "VS_REDIS_URL",
        "VS_PUBLIC_BASE_URL",
        "VS_OPENROUTER_API_KEY",
        "VS_ANTHROPIC_API_KEY",
        "VS_REPLICATE_API_TOKEN",
        "VS_FAL_API_KEY",
        "VS_PEXELS_API_KEY",
        "VS_PIXABAY_API_KEY",
        "VS_FISH_API_KEY",
        "VS_DEEPGRAM_API_KEY",
        "VS_STRIPE_SECRET_KEY",
        "VS_STRIPE_WEBHOOK_SECRET",
        "VS_METRICS_TOKEN",
    }
)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "e2e: runs real video-studio CLI subprocesses against a live FastAPI server",
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _probe_redis() -> tuple[str, bool]:
    """Return (redis_url, reachable) probing explicit env first, then localhost:6379 and compose :56379."""
    candidates: list[str] = []
    for var in ("VS_TEST_REDIS_URL", "VS_REDIS_URL"):
        val = os.environ.get(var)
        if val:
            candidates.append(val)
    candidates.extend(["redis://127.0.0.1:6379/0", "redis://127.0.0.1:56379/0"])

    seen: set[str] = set()
    for url in candidates:
        if url in seen:
            continue
        seen.add(url)
        if _redis_ping(url):
            return url, True
    return candidates[0], False


def _redis_ping(url: str) -> bool:
    import redis

    try:
        client = redis.Redis.from_url(url, socket_connect_timeout=0.5, socket_timeout=0.5)
        try:
            return bool(client.ping())
        finally:
            client.close()
    except (redis.exceptions.RedisError, OSError):
        return False


def _resolve_cli_binary() -> Path:
    candidate = Path(sys.executable).parent / "video-studio"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return candidate
    found = shutil.which("video-studio")
    if found:
        return Path(found)
    raise RuntimeError(f"installed `video-studio` CLI executable not found near {sys.executable} or on PATH")


@dataclass(frozen=True)
class CliResult:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def combined(self) -> str:
        return f"{self.stdout}\n{self.stderr}".strip()

    def json(self) -> Any:
        try:
            return json.loads(self.stdout)
        except ValueError as exc:
            raise AssertionError(
                f"video-studio {' '.join(self.args)} did not emit valid JSON on stdout.\n"
                f"rc={self.returncode}\nstdout:\n{self.stdout}\nstderr:\n{self.stderr}"
            ) from exc

    def assert_ok(self, context: str = "") -> CliResult:
        if self.returncode != 0:
            prefix = f"{context}: " if context else ""
            raise AssertionError(
                f"{prefix}`video-studio {' '.join(self.args)}` failed with rc={self.returncode}\n"
                f"stdout:\n{self.stdout}\nstderr:\n{self.stderr}"
            )
        return self


@dataclass
class E2EServer:
    base_url: str
    tenant_id: str
    api_key: str
    data_dir: Path
    database_url: str
    redis_url: str
    redis_available: bool
    cli_bin: Path

    def create_tenant(self, name: str | None = None, plan: str = "business") -> tuple[str, str]:
        from video_studio.db import create_tenant, session_scope

        label = name or f"e2e-{uuid.uuid4().hex[:8]}"
        with session_scope() as db:
            tenant, key = create_tenant(db, label, plan)
            return str(tenant.id), key

    def run_cli(
        self,
        *args: str,
        api_key: str | None = ...,  # type: ignore[assignment]
        api_url: str | None = ...,  # type: ignore[assignment]
        cli_config: Path | None = None,
        extra_env: dict[str, str] | None = None,
        cwd: Path | None = None,
        timeout: float = 60.0,
    ) -> CliResult:
        env = {k: v for k, v in os.environ.items() if k not in _STRIPPED_CLI_ENV_VARS}
        env["NO_COLOR"] = "1"
        env["COLUMNS"] = "200"

        resolved_url = self.base_url if api_url is ... else api_url
        if resolved_url is not None:
            env["VS_API_URL"] = resolved_url

        resolved_key = self.api_key if api_key is ... else api_key
        if resolved_key is not None:
            env["VS_API_KEY"] = resolved_key

        config_path = cli_config or (self.data_dir / "_e2e_cli_nonexistent_config.json")
        env["VS_CLI_CONFIG"] = str(config_path)

        if extra_env:
            env.update(extra_env)

        proc = subprocess.run(
            [str(self.cli_bin), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            cwd=str(cwd) if cwd else None,
            check=False,
        )
        return CliResult(args=tuple(args), returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


@pytest.fixture(scope="session")
def e2e_server(database: str, tmp_path_factory: pytest.TempPathFactory) -> E2EServer:
    """Boot the real FastAPI app on an ephemeral localhost port backed by test Postgres + Redis + offline providers."""
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    data_dir = tmp_path_factory.mktemp("vs-e2e-data")
    redis_url, redis_ok = _probe_redis()

    overrides = {
        "VS_DATABASE_URL": database,
        "VS_DATA_DIR": str(data_dir),
        "VS_PUBLIC_BASE_URL": base_url,
        "VS_SIGNING_SECRET": "test-signing-secret-not-for-production",
        "VS_REDIS_URL": redis_url,
        "VS_RATE_LIMIT_BACKEND": "redis" if redis_ok else "memory",
        "VS_CELERY_EAGER": "true",
        "VS_SCRIPT_PROVIDER": "deterministic",
        "VS_MEDIA_PROVIDER": "procedural",
        "VS_TTS_PROVIDER": "espeak",
        "VS_CAPTION_TIMING": "estimate",
        "VS_PIPELINE": "legacy",
        "VS_RESEARCH": "off",
        "VS_METADATA_LLM": "off",
        "VS_STUDIO_ANIMATION": "fake",
        "VS_PUBLISHING_ENABLED": "false",
    }
    previous = {k: os.environ.get(k) for k in overrides}
    os.environ.update(overrides)

    from video_studio import api as api_mod
    from video_studio import worker as worker_mod
    from video_studio.config import get_settings
    from video_studio.db import create_tenant, session_scope

    get_settings.cache_clear()
    api_mod._LIMITER = None
    worker_mod.celery_app.conf.task_always_eager = True
    worker_mod.celery_app.conf.task_eager_propagates = True

    # Run enqueued Celery tasks on a local thread pool so POST /v1/jobs, /v1/batches, and /v1/experiments
    # return HTTP 202 `queued` immediately (matching production Celery workers and avoiding client 30s read
    # timeouts on multi-job endpoints) while still executing the real offline render pipeline.
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="e2e-worker")
    orig_enqueue = worker_mod.enqueue

    def _async_enqueue(job_id: uuid.UUID) -> None:
        executor.submit(worker_mod.generate.apply, args=[str(job_id)])

    worker_mod.enqueue = _async_enqueue  # type: ignore[assignment]

    with session_scope() as db:
        tenant, api_key = create_tenant(db, "e2e-cli-primary", "business")
        tenant_id = str(tenant.id)

    uv_config = uvicorn.Config(
        api_mod.app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    uv_server = uvicorn.Server(uv_config)
    uv_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    errors: list[BaseException] = []

    def _serve() -> None:
        try:
            uv_server.run()
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    thread = threading.Thread(target=_serve, name="e2e-uvicorn", daemon=True)
    thread.start()

    deadline = time.monotonic() + 15.0
    healthy = False
    while time.monotonic() < deadline:
        if errors:
            raise RuntimeError(f"uvicorn server thread crashed: {errors[0]!r}") from errors[0]
        try:
            resp = httpx.get(f"{base_url}/health", timeout=1.0)
            if resp.status_code == 200 and resp.json().get("status") == "ok":
                healthy = True
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.05)

    if not healthy:
        uv_server.should_exit = True
        thread.join(timeout=5.0)
        raise RuntimeError(f"uvicorn server did not become healthy on {base_url} within 15s")

    handle = E2EServer(
        base_url=base_url,
        tenant_id=tenant_id,
        api_key=api_key,
        data_dir=data_dir,
        database_url=database,
        redis_url=redis_url,
        redis_available=redis_ok,
        cli_bin=_resolve_cli_binary(),
    )

    try:
        yield handle
    finally:
        worker_mod.enqueue = orig_enqueue
        uv_server.should_exit = True
        thread.join(timeout=10.0)
        executor.shutdown(wait=True, cancel_futures=True)
        for key, old_val in previous.items():
            if old_val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_val
        api_mod._LIMITER = None
        get_settings.cache_clear()


@pytest.fixture(scope="session")
def sample_mp4(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Tiny valid MP4 (320x240 H.264 + AAC, 2s) built via ffmpeg for asset/upload tests."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    out = tmp_path_factory.mktemp("vs-e2e-media") / "sample_clip.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=24:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=44100:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(out),
        ],
        check=True,
    )
    return out


@pytest.fixture(scope="session")
def sample_wav(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Tiny valid 22050Hz mono WAV (1.5s) built via ffmpeg for voiceover upload tests."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    out = tmp_path_factory.mktemp("vs-e2e-audio") / "sample_voiceover.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:sample_rate=22050:duration=1.5",
            "-ac",
            "1",
            str(out),
        ],
        check=True,
    )
    return out


def ffprobe_json(path: Path) -> dict[str, Any]:
    """Run ffprobe on a media file and return parsed streams + format metadata."""
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return json.loads(proc.stdout)
