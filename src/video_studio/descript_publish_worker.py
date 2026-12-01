"""Render an admitted cut and atomically expose its private revision after artifact storage succeeds."""

from dataclasses import replace
from uuid import UUID

from sqlalchemy import select

from video_studio.db import Job, JobStatus, session_scope, utcnow
from video_studio.render import RenderError
from video_studio.studio import jobs
from video_studio.studio import usage as meter


def render(ctx):
    project = jobs.load_project(ctx.job)
    snapshot = ctx.options["_publish_source"]
    if (str(project.upload_id or ""), str(project.source_job_id or "")) != (snapshot["upload_id"], snapshot["job_id"]):
        raise RenderError("the composition source changed after publication was requested")
    project.name, project.edl, project.transcript = snapshot["title"], snapshot["edl"], snapshot["transcript"]
    project.duration_ms = snapshot["duration_ms"]
    source = jobs.locate(ctx.settings, project)
    if jobs._sha256(source.path) != snapshot["sha256"]:
        raise RenderError("the source does not match its verified digest")
    if ctx.options["media_type"] == "Audio":
        if not source.has_audio:
            raise RenderError("the composition has no audio track")
        source = replace(source, has_video=False, width=0, height=0)
    elif not source.has_video:
        raise RenderError("the composition has no video track")
    summary = jobs.run_render(ctx, project=project, source=source)
    if jobs._sha256(source.path) != snapshot["sha256"]:
        raise RenderError("the source changed while rendering")
    return summary


def finish(jid: UUID, claim_attempt: int, summary: dict) -> JobStatus:
    from video_studio.descript_publish import SharingWithdrawn, pin_render
    from video_studio.studio_api import owned_project

    with session_scope() as db:
        owner = db.scalar(select(Job.tenant_id).where(Job.id == jid))
        project = owned_project(db, owner, UUID(summary["project_id"]), lock=True)
        job = db.scalar(select(Job).where(Job.id == jid, Job.tenant_id == project.tenant_id).with_for_update())
        if job.status != JobStatus.RUNNING or job.attempts != claim_attempt:
            return job.status
        now = utcnow()
        if job.cancel_requested:
            job.status, job.finished_at = JobStatus.CANCELLED, now
            return job.status
        job.result = {key: value for key, value in summary.items() if key != "usage"}
        job.status, job.finished_at, job.stage, job.progress, job.detail = JobStatus.SUCCEEDED, now, None, 1.0, "done"
        try:
            pin_render(db, project, job, historical=True)
        except SharingWithdrawn:
            job.status, job.result, job.detail = JobStatus.CANCELLED, None, "Sharing withdrawn."
            return job.status
        meter.record(db, project.tenant_id, summary["usage"], job.id, project.id)
        return job.status
