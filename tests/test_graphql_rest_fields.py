"""GraphQL resolvers map REST models field by field, so a REST field added later cannot crash them.

These run without a database: they feed the mappers REST models directly.
"""

import uuid
from datetime import UTC, datetime

import video_studio.api  # noqa: F401  (api and agent_api import each other: load api first)
from video_studio import agent_api, api
from video_studio.db import JobStatus
from video_studio.gql.agent_runs import AgentRun
from video_studio.gql.jobs import Job

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class FutureJobOut(api.JobOut):
    """A JobOut as a later release of the REST API might return it: one extra field."""

    future_field: str = "added later"


class FutureRunOut(agent_api.RunOut):
    future_field: str = "added later"


def _job_out(cls=api.JobOut, **extra):
    return cls(
        id=uuid.uuid4(),
        topic="t",
        template="default",
        status=JobStatus.SUCCEEDED,
        stage=None,
        progress=1.0,
        detail=None,
        attempts=1,
        error=None,
        result=None,
        created_at=NOW,
        started_at=NOW,
        finished_at=NOW,
        **extra,
    )


def _run_out(cls=agent_api.RunOut):
    return cls(
        id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        status="done",
        stop_reason=None,
        error=None,
        model="m",
        tool_calls=0,
        model_calls=1,
        input_tokens=1,
        output_tokens=1,
        cache_write_tokens=0,
        cache_read_tokens=0,
        claude_usd=0.0,
        claude_unsettled_usd=0.0,
        started_at=NOW,
        finished_at=NOW,
    )


def test_job_exposes_rest_kind():
    out = _job_out(kind="caption")
    assert Job.of(out).kind == "caption"


def test_job_ignores_an_extra_rest_field():
    out = _job_out(FutureJobOut, future_field="x")
    job = Job.of(out)
    assert job.id == out.id and job.status == "succeeded"


def test_run_exposes_interrupted_at():
    out = _run_out().model_copy(update={"interrupted_at": NOW})
    assert AgentRun.of(out).interrupted_at == NOW


def test_run_ignores_an_extra_rest_field():
    out = _run_out(FutureRunOut)
    run = AgentRun.of(out)
    assert run.id == out.id and run.interrupted_at is None
