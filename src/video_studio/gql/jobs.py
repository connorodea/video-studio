"""Jobs slice: the reference slice the other gql modules copy.

Pattern: a strawberry type generated from the REST pydantic model, query/mutation classes whose
resolvers call the REST handler through `rest()` with the context's tenant and session.
"""

import uuid
from datetime import datetime

import strawberry
from strawberry.scalars import JSON

from video_studio import api
from video_studio.gql.context import Info, rest


@strawberry.experimental.pydantic.type(model=api.JobOut)
class Job:
    id: strawberry.auto
    topic: strawberry.auto
    template: strawberry.auto
    source_job_id: strawberry.auto
    source_upload_id: strawberry.auto
    options: JSON | None
    status: str
    stage: strawberry.auto
    progress: strawberry.auto
    detail: strawberry.auto
    attempts: strawberry.auto
    error: strawberry.auto
    result: JSON | None
    created_at: strawberry.auto
    started_at: strawberry.auto
    finished_at: strawberry.auto
    purged_at: strawberry.auto


def to_job(out: api.JobOut) -> Job:
    return Job.from_pydantic(out, extra={"status": out.status.value})


@strawberry.type
class JobsQuery:
    @strawberry.field(description="One job owned by the caller's tenant.")
    def job(self, info: Info, id: uuid.UUID) -> Job:
        return to_job(rest(api.get_job, id, info.context.tenant_id, info.context.db))

    @strawberry.field(description="Newest first. Pass the last job's createdAt as `before` for the next page.")
    def jobs(self, info: Info, limit: int = 20, before: datetime | None = None) -> list[Job]:
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        return [to_job(j) for j in rest(api.list_jobs, info.context.tenant_id, info.context.db, limit, before)]


@strawberry.type
class JobsMutation:
    @strawberry.mutation(description="Ask a job to stop. A queued job is cancelled at once.")
    def cancel_job(self, info: Info, id: uuid.UUID) -> Job:
        return to_job(rest(api.cancel_job, id, info.context.tenant_id, info.context.db))


QUERY = JobsQuery
MUTATION = JobsMutation
