"""TDD proving tests for attempt fencing (RISK-0004) and capacity-deferral retry preservation (RISK-0005)."""

from __future__ import annotations

import json
import threading
import types
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update

from video_studio import jobs, worker
from video_studio.config import Settings, get_settings
from video_studio.db import Job, JobStatus, StudioProject, StudioUsage, Tenant, session_scope, utcnow
from video_studio.jobs import JobDeferred, claim, execute, reap_stale
from video_studio.pipeline import Cancelled
from video_studio.providers.base import ProviderError
from video_studio.render import RenderError
from video_studio.storage import job_dir
from video_studio.studio import jobs as studio_jobs
from video_studio.studio import usage as studio_meter
from video_studio.usage import current_usage

pytestmark = pytest.mark.db

_FAKE_PROVIDERS = types.SimpleNamespace(director=None)
_FAKE_TEMPLATE = types.SimpleNamespace(id="bold")
_FAKE_BUNDLE = {"title": "fenced", "source": "fallback"}


class _RecordingStore:
    """In-memory S3 stand-in capturing exact uploaded bytes per object key in call order."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.uploads: list[tuple[str, bytes, str]] = []
        self.objects: dict[str, bytes] = {}

    def put_file(self, key: str, path: Path, content_type: str) -> None:
        payload = path.read_bytes()
        with self._lock:
            self.uploads.append((key, payload, content_type))
            self.objects[key] = payload


def _make_job(tenant_id: str, **kw: object) -> uuid.UUID:
    with session_scope() as db:
        row = Job(tenant_id=uuid.UUID(tenant_id), topic="fencing test", **kw)
        db.add(row)
        db.flush()
        return row.id


def _s3_settings(data_dir: Path) -> Settings:
    return get_settings().model_copy(update={"data_dir": data_dir, "storage_backend": "s3"})


def _local_settings(data_dir: Path) -> Settings:
    return get_settings().model_copy(update={"data_dir": data_dir, "storage_backend": "local"})


def _write_video_artifacts(directory: Path, marker: bytes) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "work").mkdir(parents=True, exist_ok=True)
    (directory / "work" / "scratch.tmp").write_bytes(marker)
    (directory / "output.mp4").write_bytes(marker)
    (directory / "captions.srt").write_text(f"1\n00:00:00,000 --> 00:00:01,000\n{marker.decode()}\n", encoding="utf-8")
    (directory / "timeline.json").write_text(json.dumps({"marker": marker.decode()}), encoding="utf-8")


def _patch_video_deps(monkeypatch: pytest.MonkeyPatch, run_fn) -> None:
    monkeypatch.setattr(jobs, "run_pipeline", run_fn)
    monkeypatch.setattr("video_studio.metadata.write_bundle", lambda *_a, **_k: dict(_FAKE_BUNDLE))
    monkeypatch.setattr("video_studio.templates.get_template", lambda _name: _FAKE_TEMPLATE)


def _mark_stale_and_reap(job_id: uuid.UUID) -> None:
    stale_ts = utcnow() - timedelta(seconds=jobs.STALE_AFTER_S + 30)
    with session_scope() as db:
        db.execute(update(Job).where(Job.id == job_id).values(heartbeat_at=stale_ts))
    assert job_id in set(reap_stale())


def test_stale_attempt_finishing_while_newer_attempt_runs_is_fenced(make_tenant, monkeypatch, tmp_path):
    """Attempt 1 finishing while attempt 2 is RUNNING writes nothing to DB, canonical dir, S3, or usage."""
    tid, _ = make_tenant("fence-while-running", plan="business")
    tenant_uuid = uuid.UUID(tid)
    job_id = _make_job(tid, status=JobStatus.QUEUED)
    settings = _s3_settings(tmp_path)
    store = _RecordingStore()
    monkeypatch.setattr("video_studio.objectstore.from_settings", lambda _s: store)

    a1_started, a1_release = threading.Event(), threading.Event()
    a2_started, a2_release = threading.Event(), threading.Event()
    calls_lock = threading.Lock()
    call_count = 0

    def scripted_pipeline(_topic, directory, _providers, _settings, *, on_stage, is_cancelled, on_progress, **_kw):
        nonlocal call_count
        with calls_lock:
            call_count += 1
            n = call_count
        if n == 1:
            on_stage("script")
            on_progress(0.2, "attempt-1")
            _write_video_artifacts(directory, b"stale-attempt-1")
            a1_started.set()
            assert a1_release.wait(10.0)
            on_stage("stale-stage")
            on_progress(0.95, "stale-progress")
            return {"duration_ms": 59_000, "size_bytes": 111}
        on_stage("render")
        on_progress(0.6, "attempt-2-encoding")
        _write_video_artifacts(directory, b"fresh-attempt-2")
        a2_started.set()
        assert a2_release.wait(10.0)
        assert is_cancelled() is False
        return {"duration_ms": 12_000, "size_bytes": 222}

    _patch_video_deps(monkeypatch, scripted_pipeline)
    results: dict[int, JobStatus] = {}
    t1 = threading.Thread(target=lambda: results.__setitem__(1, execute(job_id, settings, _FAKE_PROVIDERS, False)))
    t2 = threading.Thread(target=lambda: results.__setitem__(2, execute(job_id, settings, _FAKE_PROVIDERS, False)))
    canonical = job_dir(settings.data_dir, tenant_uuid, job_id)
    try:
        t1.start()
        assert a1_started.wait(10.0)
        _mark_stale_and_reap(job_id)

        t2.start()
        assert a2_started.wait(10.0)

        # Let stale attempt 1 finish while attempt 2 is actively RUNNING.
        a1_release.set()
        t1.join(10.0)
        assert not t1.is_alive()

        with session_scope() as db:
            row = db.get(Job, job_id)
            tenant = db.get(Tenant, tenant_uuid)
            assert row.status == JobStatus.RUNNING
            assert row.attempts == 2
            assert row.stage == "render"
            assert row.progress == pytest.approx(0.6)
            assert row.detail == "attempt-2-encoding"
            assert row.result is None
            assert current_usage(db, tenant, utcnow()).render_seconds_used == 0

        assert store.uploads == []
        assert not (canonical / "output.mp4").exists()

        # Now let attempt 2 finish.
        a2_release.set()
        t2.join(10.0)
        assert not t2.is_alive()
    finally:
        a1_release.set()
        a2_release.set()
        if t1.is_alive():
            t1.join(5.0)
        if t2.is_alive():
            t2.join(5.0)

    assert results[2] == JobStatus.SUCCEEDED
    with session_scope() as db:
        row = db.get(Job, job_id)
        tenant = db.get(Tenant, tenant_uuid)
        assert row.status == JobStatus.SUCCEEDED
        assert row.attempts == 2
        assert row.result["duration_ms"] == 12_000
        assert current_usage(db, tenant, utcnow()).render_seconds_used == 12

    assert (canonical / "output.mp4").read_bytes() == b"fresh-attempt-2"
    assert not (canonical / "work").exists()
    assert not (canonical.parent / ".attempts").exists()
    mp4_key = f"tenants/{tenant_uuid}/jobs/{job_id}/output.mp4"
    assert store.objects[mp4_key] == b"fresh-attempt-2"
    assert all(payload != b"stale-attempt-1" for _, payload, _ in store.uploads)


def test_stale_attempt_finishing_after_newer_attempt_succeeded_is_fenced(make_tenant, monkeypatch, tmp_path):
    """Attempt 1 finishing after attempt 2 SUCCEEDED leaves canonical files, S3, Job row, and usage intact."""
    tid, _ = make_tenant("fence-after-succeeded", plan="business")
    tenant_uuid = uuid.UUID(tid)
    job_id = _make_job(tid, status=JobStatus.QUEUED)
    settings = _s3_settings(tmp_path)
    store = _RecordingStore()
    monkeypatch.setattr("video_studio.objectstore.from_settings", lambda _s: store)

    a1_started, a1_release = threading.Event(), threading.Event()
    calls_lock = threading.Lock()
    call_count = 0

    def scripted_pipeline(_topic, directory, _providers, _settings, **_kw):
        nonlocal call_count
        with calls_lock:
            call_count += 1
            n = call_count
        if n == 1:
            _write_video_artifacts(directory, b"old-slow-attempt-1")
            a1_started.set()
            assert a1_release.wait(10.0)
            return {"duration_ms": 48_000, "size_bytes": 100}
        _write_video_artifacts(directory, b"winner-attempt-2")
        return {"duration_ms": 15_000, "size_bytes": 200}

    _patch_video_deps(monkeypatch, scripted_pipeline)
    t1 = threading.Thread(target=lambda: execute(job_id, settings, _FAKE_PROVIDERS, False))
    try:
        t1.start()
        assert a1_started.wait(10.0)
        _mark_stale_and_reap(job_id)

        # Attempt 2 runs to completion while attempt 1 is still in flight.
        assert execute(job_id, settings, _FAKE_PROVIDERS, False) == JobStatus.SUCCEEDED
        uploads_after_winner = len(store.uploads)
        assert uploads_after_winner >= 3

        # Attempt 1 wakes up late and tries to publish its stale output.
        a1_release.set()
        t1.join(10.0)
        assert not t1.is_alive()
    finally:
        a1_release.set()
        if t1.is_alive():
            t1.join(5.0)

    canonical = job_dir(settings.data_dir, tenant_uuid, job_id)
    assert (canonical / "output.mp4").read_bytes() == b"winner-attempt-2"
    assert len(store.uploads) == uploads_after_winner
    assert store.objects[f"tenants/{tenant_uuid}/jobs/{job_id}/output.mp4"] == b"winner-attempt-2"
    assert not (canonical.parent / ".attempts").exists()

    with session_scope() as db:
        row = db.get(Job, job_id)
        tenant = db.get(Tenant, tenant_uuid)
        assert row.status == JobStatus.SUCCEEDED
        assert row.attempts == 2
        assert row.result["duration_ms"] == 15_000
        assert current_usage(db, tenant, utcnow()).render_seconds_used == 15


@pytest.mark.parametrize("stale_finishes_first", [True, False])
def test_studio_job_fences_studio_usage_rows_and_files(make_tenant, monkeypatch, tmp_path, stale_finishes_first):
    """StudioUsage deduplicates by job_id; a stale studio attempt must never record charges ahead of or after winner."""
    tid, _ = make_tenant(f"fence-studio-{stale_finishes_first}", plan="business")
    tenant_uuid = uuid.UUID(tid)
    with session_scope() as db:
        project = StudioProject(tenant_id=tenant_uuid, name="talk")
        db.add(project)
        db.flush()
        project_id = project.id
        job = Job(
            tenant_id=tenant_uuid,
            topic="transcribe",
            kind="studio_transcribe",
            options={"project_id": str(project_id)},
            status=JobStatus.QUEUED,
        )
        db.add(job)
        db.flush()
        job_id = job.id

    settings = _local_settings(tmp_path)
    a1_started, a1_release = threading.Event(), threading.Event()
    a2_started, a2_release = threading.Event(), threading.Event()
    calls_lock = threading.Lock()
    call_count = 0

    def fake_studio_transcribe(ctx: studio_jobs.Context) -> dict:
        nonlocal call_count
        with calls_lock:
            call_count += 1
            n = call_count
        ctx.dir.mkdir(parents=True, exist_ok=True)
        if n == 1:
            (ctx.dir / "transcript.txt").write_text("stale transcript", encoding="utf-8")
            a1_started.set()
            assert a1_release.wait(10.0)
            return {
                "kind": "studio_transcribe",
                "project_id": str(project_id),
                "words": 99,
                "usage": [studio_meter.charge("media_minutes", 9.5)],
            }
        (ctx.dir / "transcript.txt").write_text("fresh transcript", encoding="utf-8")
        (ctx.dir / "edit.fcpxml").write_text(f"<asset src='file://{ctx.dir}/source.mp4'/>", encoding="utf-8")
        a2_started.set()
        assert a2_release.wait(10.0)
        return {
            "kind": "studio_transcribe",
            "project_id": str(project_id),
            "words": 24,
            "usage": [studio_meter.charge("media_minutes", 2.25)],
        }

    monkeypatch.setitem(studio_jobs.RUNNERS, "studio_transcribe", fake_studio_transcribe)
    t1 = threading.Thread(target=lambda: execute(job_id, settings, None, False))
    t2 = threading.Thread(target=lambda: execute(job_id, settings, None, False))
    try:
        t1.start()
        assert a1_started.wait(10.0)
        _mark_stale_and_reap(job_id)

        t2.start()
        assert a2_started.wait(10.0)

        if stale_finishes_first:
            a1_release.set()
            t1.join(10.0)
            a2_release.set()
            t2.join(10.0)
        else:
            a2_release.set()
            t2.join(10.0)
            a1_release.set()
            t1.join(10.0)
    finally:
        a1_release.set()
        a2_release.set()
        if t1.is_alive():
            t1.join(5.0)
        if t2.is_alive():
            t2.join(5.0)

    canonical = job_dir(settings.data_dir, tenant_uuid, job_id)
    assert (canonical / "transcript.txt").read_text(encoding="utf-8") == "fresh transcript"
    fcpxml = (canonical / "edit.fcpxml").read_text(encoding="utf-8")
    assert f"file://{canonical}/source.mp4" in fcpxml and ".attempts" not in fcpxml

    with session_scope() as db:
        row = db.get(Job, job_id)
        assert row.status == JobStatus.SUCCEEDED
        assert row.attempts == 2
        assert row.result["words"] == 24
        assert row.result["charged"] == [studio_meter.charge("media_minutes", 2.25)]
        usage_rows = db.scalars(select(StudioUsage).where(StudioUsage.job_id == job_id)).all()
        assert len(usage_rows) == 1
        assert usage_rows[0].kind == "media_minutes"
        assert usage_rows[0].quantity == pytest.approx(2.25)
        assert usage_rows[0].project_id == project_id


def test_superseded_attempt_observes_cancel_without_cancelling_newer_attempt(make_tenant, monkeypatch, tmp_path):
    """A superseded attempt sees is_cancelled()==True and aborts, but never marks the newer attempt CANCELLED."""
    tid, _ = make_tenant("fence-cancel", plan="business")
    job_id = _make_job(tid, status=JobStatus.QUEUED)
    settings = _local_settings(tmp_path)

    a1_started, a1_release = threading.Event(), threading.Event()
    a2_started, a2_release = threading.Event(), threading.Event()
    observed_cancel_in_a1: list[bool] = []
    calls_lock = threading.Lock()
    call_count = 0

    def scripted_pipeline(_topic, directory, _providers, _settings, *, is_cancelled, **_kw):
        nonlocal call_count
        with calls_lock:
            call_count += 1
            n = call_count
        if n == 1:
            assert is_cancelled() is False
            a1_started.set()
            assert a1_release.wait(10.0)
            observed_cancel_in_a1.append(is_cancelled())
            raise Cancelled("superseded")
        a2_started.set()
        assert a2_release.wait(10.0)
        _write_video_artifacts(directory, b"attempt-2-video")
        return {"duration_ms": 5_000, "size_bytes": 50}

    _patch_video_deps(monkeypatch, scripted_pipeline)
    t1 = threading.Thread(target=lambda: execute(job_id, settings, _FAKE_PROVIDERS, False))
    t2 = threading.Thread(target=lambda: execute(job_id, settings, _FAKE_PROVIDERS, False))
    try:
        t1.start()
        assert a1_started.wait(10.0)
        _mark_stale_and_reap(job_id)

        t2.start()
        assert a2_started.wait(10.0)

        a1_release.set()
        t1.join(10.0)
        assert observed_cancel_in_a1 == [True]
        with session_scope() as db:
            row = db.get(Job, job_id)
            assert row.status == JobStatus.RUNNING
            assert row.attempts == 2
            assert row.finished_at is None

        a2_release.set()
        t2.join(10.0)
    finally:
        a1_release.set()
        a2_release.set()
        if t1.is_alive():
            t1.join(5.0)
        if t2.is_alive():
            t2.join(5.0)

    with session_scope() as db:
        row = db.get(Job, job_id)
        assert row.status == JobStatus.SUCCEEDED
        assert row.attempts == 2


@pytest.mark.parametrize(
    "boom",
    [
        ProviderError("transient 503", retryable=True),
        RenderError("permanent render error"),
        RuntimeError("unexpected crash"),
    ],
)
def test_superseded_attempt_errors_do_not_requeue_or_fail_newer_attempt(make_tenant, monkeypatch, tmp_path, boom):
    tid, _ = make_tenant(f"fence-err-{type(boom).__name__}", plan="business")
    tenant_uuid = uuid.UUID(tid)
    job_id = _make_job(tid, status=JobStatus.QUEUED)
    settings = _local_settings(tmp_path)

    a1_started, a1_release = threading.Event(), threading.Event()
    a2_started, a2_release = threading.Event(), threading.Event()
    a1_outcome: list[object] = []
    calls_lock = threading.Lock()
    call_count = 0

    def scripted_pipeline(_topic, directory, _providers, _settings, **_kw):
        nonlocal call_count
        with calls_lock:
            call_count += 1
            n = call_count
        if n == 1:
            (directory / "director").mkdir(parents=True, exist_ok=True)
            (directory / "director" / "summary.json").write_text('{"stage": "stale"}', encoding="utf-8")
            a1_started.set()
            assert a1_release.wait(10.0)
            raise boom
        a2_started.set()
        assert a2_release.wait(10.0)
        _write_video_artifacts(directory, b"good-attempt-2")
        return {"duration_ms": 8_000, "size_bytes": 80}

    _patch_video_deps(monkeypatch, scripted_pipeline)

    def run_a1() -> None:
        try:
            a1_outcome.append(execute(job_id, settings, _FAKE_PROVIDERS, False))
        except BaseException as exc:
            a1_outcome.append(exc)

    t1 = threading.Thread(target=run_a1)
    t2 = threading.Thread(target=lambda: execute(job_id, settings, _FAKE_PROVIDERS, False))
    try:
        t1.start()
        assert a1_started.wait(10.0)
        _mark_stale_and_reap(job_id)

        t2.start()
        assert a2_started.wait(10.0)

        a1_release.set()
        t1.join(10.0)
        assert len(a1_outcome) == 1 and not isinstance(a1_outcome[0], BaseException)

        with session_scope() as db:
            row = db.get(Job, job_id)
            assert row.status == JobStatus.RUNNING
            assert row.attempts == 2
            assert row.error is None
            assert row.result is None

        canonical = job_dir(settings.data_dir, tenant_uuid, job_id)
        assert not (canonical / "director" / "summary.json").exists()

        a2_release.set()
        t2.join(10.0)
    finally:
        a1_release.set()
        a2_release.set()
        if t1.is_alive():
            t1.join(5.0)
        if t2.is_alive():
            t2.join(5.0)

    with session_scope() as db:
        assert db.get(Job, job_id).status == JobStatus.SUCCEEDED


def test_genuine_final_failure_preserves_partial_director_summary_and_deferred_heartbeat_is_fenced(
    make_tenant, monkeypatch, tmp_path
):
    tid, _ = make_tenant("fence-partial-and-deferred", plan="business")
    tenant_uuid = uuid.UUID(tid)
    job_id = _make_job(tid, status=JobStatus.QUEUED)
    settings = _local_settings(tmp_path)

    def failing_director(_topic, directory, _providers, _settings, **_kw):
        (directory / "director").mkdir(parents=True, exist_ok=True)
        (directory / "director" / "summary.json").write_text('{"stopped_at": "critic"}', encoding="utf-8")
        raise RenderError("gate failed")

    _patch_video_deps(monkeypatch, failing_director)
    assert execute(job_id, settings, _FAKE_PROVIDERS, final_attempt=True) == JobStatus.FAILED
    with session_scope() as db:
        row = db.get(Job, job_id)
        assert row.status == JobStatus.FAILED
        assert row.result == {"director": {"stopped_at": "critic"}}
    assert (job_dir(settings.data_dir, tenant_uuid, job_id) / "director" / "summary.json").is_file()

    # Pre-claim JobDeferred must never overwrite heartbeat_at if the job already moved to RUNNING.
    running_id = _make_job(tid, status=JobStatus.QUEUED)
    fixed_hb = utcnow() - timedelta(seconds=42)

    def race_claim(jid: uuid.UUID):
        with session_scope() as db:
            db.execute(update(Job).where(Job.id == jid).values(status=JobStatus.RUNNING, heartbeat_at=fixed_hb))
        raise JobDeferred(str(jid))

    monkeypatch.setattr(jobs, "_claim", race_claim)
    with pytest.raises(JobDeferred):
        claim(running_id)
    with session_scope() as db:
        assert db.get(Job, running_id).heartbeat_at == fixed_hb


def test_capacity_deferrals_past_max_retries_run_when_capacity_opens_and_keep_full_retry_budget(
    make_tenant, monkeypatch, tmp_path
):
    """Capacity deferrals past max_retries do not fail or spend retries; transient errors keep full budget."""
    monkeypatch.setenv("VS_MAX_RETRIES", "2")
    monkeypatch.setenv("VS_DATA_DIR", str(tmp_path))
    monkeypatch.setitem(worker.celery_app.conf, "task_eager_propagates", False)
    get_settings.cache_clear()

    tid, _ = make_tenant("defer-budget", plan="free")
    blocker_id = _make_job(tid, status=JobStatus.RUNNING, started_at=utcnow(), heartbeat_at=utcnow())
    job_id = _make_job(tid, status=JobStatus.QUEUED)
    monkeypatch.setattr(
        "video_studio.usage.plan_for",
        lambda _t: types.SimpleNamespace(max_concurrent_jobs=1, max_video_seconds=60),
    )

    deferrals_to_force = 5  # strictly greater than max_retries=2
    deliveries = 0
    pipeline_runs = 0
    final_flags: list[bool] = []
    countdowns: list[int] = []

    real_execute = jobs.execute

    def tracked_execute(jid, settings, providers, final_attempt):
        nonlocal deliveries
        deliveries += 1
        if deliveries == deferrals_to_force + 1:
            with session_scope() as db:
                db.execute(
                    update(Job).where(Job.id == blocker_id).values(status=JobStatus.SUCCEEDED, finished_at=utcnow())
                )
        return real_execute(jid, settings, _FAKE_PROVIDERS, final_attempt=final_attempt)

    def flaky_then_ok(_topic, directory, _providers, _settings, **_kw):
        nonlocal pipeline_runs
        pipeline_runs += 1
        if pipeline_runs <= 2:  # spends both max_retries=2 failure retries after the 5 deferrals
            raise ProviderError(f"transient upstream 503 #{pipeline_runs}", retryable=True)
        _write_video_artifacts(directory, b"recovered-after-deferrals")
        return {"duration_ms": 6_000, "size_bytes": 60}

    orig_retry = worker.generate.retry

    def spy_retry(*args, **kwargs):
        countdowns.append(kwargs.get("countdown"))
        return orig_retry(*args, **kwargs)

    def spy_execute(jid, settings, providers, final_attempt):
        if deliveries >= deferrals_to_force:
            final_flags.append(final_attempt)
        return tracked_execute(jid, settings, providers, final_attempt)

    _patch_video_deps(monkeypatch, flaky_then_ok)
    monkeypatch.setattr(worker, "execute", spy_execute)
    monkeypatch.setattr(worker.generate, "retry", spy_retry)

    result = worker.generate.apply(args=(str(job_id),))
    assert result.get() == JobStatus.SUCCEEDED.value
    assert deliveries == deferrals_to_force + 3  # 5 deferrals + 2 transient failures + 1 final success
    assert countdowns == [20, 20, 20, 20, 20, 15, 30]
    assert final_flags == [False, False, True]

    with session_scope() as db:
        row = db.get(Job, job_id)
        assert row.status == JobStatus.SUCCEEDED
        assert row.attempts == 3


def test_real_retryable_errors_spend_retries_and_stop_at_max_retries(make_tenant, monkeypatch, tmp_path):
    """A genuine RetryableJobError spends one retry per failure and stops cleanly at max_retries as FAILED."""
    monkeypatch.setenv("VS_MAX_RETRIES", "2")
    monkeypatch.setenv("VS_DATA_DIR", str(tmp_path))
    monkeypatch.setitem(worker.celery_app.conf, "task_eager_propagates", False)
    get_settings.cache_clear()

    tid, _ = make_tenant("retry-cap", plan="business")
    job_id = _make_job(tid, status=JobStatus.QUEUED)
    countdowns: list[int] = []
    final_flags: list[bool] = []
    real_execute = jobs.execute

    def always_transient(*_a, **_kw):
        raise ProviderError("upstream 503", retryable=True)

    orig_retry = worker.generate.retry

    def spy_retry(*args, **kwargs):
        countdowns.append(kwargs.get("countdown"))
        return orig_retry(*args, **kwargs)

    def spy_execute(jid, settings, providers, final_attempt):
        final_flags.append(final_attempt)
        return real_execute(jid, settings, _FAKE_PROVIDERS, final_attempt=final_attempt)

    _patch_video_deps(monkeypatch, always_transient)
    monkeypatch.setattr(worker, "execute", spy_execute)
    monkeypatch.setattr(worker.generate, "retry", spy_retry)

    result = worker.generate.apply(args=(str(job_id),))
    assert result.get() == JobStatus.FAILED.value
    assert countdowns == [15, 30]
    assert final_flags == [False, False, True]

    with session_scope() as db:
        row = db.get(Job, job_id)
        assert row.status == JobStatus.FAILED
        assert row.attempts == 3
        assert row.finished_at is not None
        assert "upstream 503" in (row.error or "")
