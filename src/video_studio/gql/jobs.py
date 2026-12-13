"""Jobs slice: read and cancel render jobs through the REST handlers."""

import uuid
from datetime import datetime

import strawberry

from video_studio import api
from video_studio.gql.context import ArgumentError, Info, from_rest, rest


@strawberry.type
class Job:
    id: uuid.UUID
    topic: str
    template: str
    kind: str
    source_job_id: uuid.UUID | None
    source_upload_id: uuid.UUID | None
    status: str
    stage: str | None
    progress: float
    detail: str | None
    attempts: int
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    purged_at: datetime | None

    @classmethod
    def of(cls, out: api.JobOut) -> "Job":
        return from_rest(cls, out, status=out.status.value)


@strawberry.type
class JobQuery:
    @strawberry.field
    def job(self, info: Info, id: uuid.UUID) -> Job:
        return Job.of(rest(api.get_job, id, info.context.tenant_id, info.context.db))

    @strawberry.field
    def jobs(
        self,
        info: Info,
        limit: int = 20,
        before: datetime | None = None,
        status: str | None = None,
    ) -> list[Job]:
        if not 1 <= limit <= 100:
            raise ArgumentError("limit must be between 1 and 100")
        parsed_status = None
        if status is not None:
            from video_studio.db import JobStatus

            try:
                parsed_status = JobStatus(status)
            except ValueError:
                allowed = ", ".join(s.value for s in JobStatus)
                raise ArgumentError(f"status must be one of {allowed}") from None
        outs = rest(
            api.list_jobs,
            info.context.tenant_id,
            info.context.db,
            limit=limit,
            before=before,
            status=parsed_status,
        )
        return [Job.of(o) for o in outs]


@strawberry.type
class JobMutation:
    @strawberry.mutation
    def cancel_job(self, info: Info, id: uuid.UUID) -> Job:
        return Job.of(rest(api.cancel_job, id, info.context.tenant_id, info.context.db))


QUERY = JobQuery
MUTATION = JobMutation
