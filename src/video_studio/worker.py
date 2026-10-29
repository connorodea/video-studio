import uuid

from celery import Celery
from celery.signals import setup_logging, worker_ready

from video_studio.config import get_settings
from video_studio.jobs import JobDeferred, RetryableJobError, execute
from video_studio.telemetry import init_telemetry

_settings = get_settings()
celery_app = Celery("video_studio", broker=_settings.redis_url, backend=None)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_always_eager=_settings.celery_eager,
    task_eager_propagates=True,
    broker_connection_retry_on_startup=True,
)
app = celery_app
init_telemetry("worker", _settings)


def periodic_pass() -> None:
    """Re-queue jobs whose worker died mid-run, and delete expired uploads of every tenant. Each part fails alone."""
    import logging

    from video_studio.db import session_scope
    from video_studio.ingest import expire_uploads
    from video_studio.jobs import reap_stale

    log = logging.getLogger(__name__)
    try:
        for job_id in reap_stale():
            enqueue(job_id)
    except Exception:
        log.warning("reaper pass failed", exc_info=True)
    try:
        with session_scope() as db:
            expired = expire_uploads(db, get_settings())
        if expired:
            log.info("deleted %d expired upload(s)", expired)
    except Exception:
        log.warning("upload expiry pass failed", exc_info=True)
    try:
        publication_pass()
    except Exception:
        log.warning("publication pass failed", exc_info=True)


def publication_pass() -> dict:
    """Send stopped uploads to reconciliation; when publishing is on, start due uploads and poll YouTube."""
    import logging

    from video_studio import publications
    from video_studio.db import session_scope

    settings = get_settings()
    with session_scope() as db:
        lost = publications.expire_leases(db)
        due = publications.due_count(db)
    if lost:
        logging.getLogger(__name__).warning("%d publication upload(s) need reconciliation", len(lost))
    if not settings.publishing_enabled:
        return {"lost": len(lost), "started": 0, "changed": 0}
    started = min(due, settings.publish_batch)
    for _ in range(started):
        publish_due.delay()
    changed = publications.poll_youtube(session_scope, settings.signing_secret)
    return {"lost": len(lost), "started": started, "changed": len(changed)}


@worker_ready.connect
def _start_reaper(**_kwargs) -> None:
    """Every 60 s run periodic_pass, so a crash never leaves a job stuck and abandoned uploads never hold disk."""
    import threading

    def loop() -> None:
        while True:
            periodic_pass()
            threading.Event().wait(60)

    threading.Thread(target=loop, name="stale-job-reaper", daemon=True).start()


@setup_logging.connect
def _json_logging(**_kwargs) -> None:
    from video_studio.observability import configure_logging

    configure_logging(get_settings().log_level)


@celery_app.task(name="video_studio.generate", bind=True, max_retries=_settings.max_retries)
def generate(self, job_id: str) -> str:
    settings = get_settings()
    final = self.request.retries >= self.max_retries
    try:
        status = execute(uuid.UUID(job_id), settings, None, final_attempt=final)
    except JobDeferred as exc:
        raise self.retry(exc=exc, countdown=20, max_retries=None) from exc
    except RetryableJobError as exc:
        raise self.retry(exc=exc, countdown=min(300, 15 * 2**self.request.retries)) from exc
    return status.value


def enqueue(job_id: uuid.UUID) -> None:
    generate.delay(str(job_id))


@celery_app.task(name="video_studio.publish_due")
def publish_due() -> str | None:
    """Upload one due publication. Takes no id on purpose: each delivery claims its own record (publications.py)."""
    from video_studio import publications
    from video_studio.db import session_scope

    result = publications.publish_due(session_scope, get_settings().signing_secret)
    return None if result is None else f"{result[0]}:{result[1].value}"
