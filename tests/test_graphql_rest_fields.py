"""GraphQL resolvers map REST models field by field, so a REST field added later cannot crash them.

These run without a database: they feed the mappers REST models directly.
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

import video_studio.api  # noqa: F401  (api and agent_api import each other: load api first)
from video_studio import (
    agent_api,
    agent_cost_api,
    agent_memory_api,
    agent_schedule_api,
    api,
    asset_api,
    channel_api,
    intel_api,
    intel_service,
    publication_api,
)
from video_studio.db import JobStatus, PublicationState
from video_studio.gql.agent_runs import AgentConversation, AgentQuery, AgentRun, AgentTurn
from video_studio.gql.assets import Asset
from video_studio.gql.channels import Channel, ChannelQuery, Publication
from video_studio.gql.intel import OutlierReport, ReferenceMetadata, ResearchQuota, TrendReport
from video_studio.gql.jobs import Job
from video_studio.gql.usage import Account, AgentCosts, AgentNote, UsageQuery

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _info():
    return SimpleNamespace(context=SimpleNamespace(tenant_id=uuid.uuid4(), db=None))


class FutureJobOut(api.JobOut):
    """A JobOut as a later release of the REST API might return it: one extra field."""

    future_field: str = "added later"


class FutureAskOut(agent_api.AskOut):
    future_field: str = "added later"


class FutureRunOut(agent_api.RunOut):
    future_field: str = "added later"


class FutureTurnOut(agent_api.TurnOut):
    future_field: str = "added later"


class FutureMessageOut(agent_api.MessageOut):
    future_field: str = "added later"


class FutureConversationDetail(agent_api.ConversationDetail):
    future_field: str = "added later"


class FutureAgentStatus(agent_api.AgentStatus):
    future_field: str = "added later"


class FutureToolOut(agent_api.ToolOut):
    future_field: str = "added later"


class FutureActionOut(agent_api.ActionOut):
    future_field: str = "added later"


class FutureScheduleOut(agent_schedule_api.ScheduleOut):
    future_field: str = "added later"


class FutureAssetOut(asset_api.AssetOut):
    future_field: str = "added later"


class FutureChannelOut(channel_api.ChannelOut):
    future_field: str = "added later"


class FuturePublicationOut(publication_api.PublicationOut):
    future_field: str = "added later"


class FutureClaudeCosts(agent_cost_api.ClaudeCosts):
    future_field: str = "added later"


class FutureProviderCosts(agent_cost_api.ProviderCosts):
    future_field: str = "added later"


class FutureCostsOut(agent_cost_api.CostsOut):
    future_field: str = "added later"


class FutureNoteOut(agent_memory_api.NoteOut):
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


def _run_out(cls=agent_api.RunOut, **extra):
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
        **extra,
    )


def test_job_exposes_rest_kind():
    out = _job_out(kind="caption")
    assert Job.of(out).kind == "caption"


def test_job_ignores_an_extra_rest_field():
    out = _job_out(FutureJobOut, future_field="x")
    job = Job.of(out)
    assert job.id == out.id and job.status == "succeeded"


def test_run_exposes_interrupted_at_and_steers_waiting():
    out = _run_out().model_copy(update={"interrupted_at": NOW, "steers_waiting": 3})
    run = AgentRun.of(out)
    assert run.interrupted_at == NOW and run.steers_waiting == 3


def test_run_and_ask_and_turn_ignore_extra_rest_fields():
    ask = FutureAskOut(id="ask_1", name="create_job", input={"topic": "t"})
    out = _run_out(FutureRunOut, asks=[ask])
    turn = AgentTurn.of(FutureTurnOut(run=out, reply="done"))
    assert turn.run.id == out.id and turn.run.asks[0].id == "ask_1" and turn.reply == "done"


def test_conversation_and_message_ignore_extra_rest_fields():
    msg = FutureMessageOut(seq=1, role="user", content=[{"type": "text", "text": "hi"}], created_at=NOW)
    out = FutureConversationDetail(
        id=uuid.uuid4(),
        title="chat",
        granted_tools=[],
        tool_modes={},
        approved_tools=[],
        created_at=NOW,
        updated_at=NOW,
        messages=[msg],
    )
    conv = AgentConversation.of(out)
    assert conv.id == out.id and conv.messages[0].seq == 1


def test_agent_queries_ignore_extra_rest_fields(monkeypatch: pytest.MonkeyPatch):
    cid = uuid.uuid4()
    sid = uuid.uuid4()
    monkeypatch.setattr(
        agent_api,
        "agent_status",
        lambda _tid, _db: FutureAgentStatus(available=True, reason=None, model="m", tenant_month_usd=1.25),
    )
    monkeypatch.setattr(
        agent_api,
        "list_tools",
        lambda _tid: [FutureToolOut(name="list_jobs", description="d", paid=False, needs_grant=False)],
    )
    monkeypatch.setattr(
        agent_api,
        "list_actions",
        lambda *_a, **_kw: [
            FutureActionOut(
                id=uuid.uuid4(),
                run_id=uuid.uuid4(),
                batch_id=None,
                tool="list_jobs",
                outcome="ok",
                status_code=200,
                arguments=None,
                created_at=NOW,
                finished_at=NOW,
            )
        ],
    )
    sched = FutureScheduleOut(
        id=sid,
        name="Daily",
        prompt="p",
        cron="0 9 * * *",
        time_zone="UTC",
        missed_policy="skip",
        mode="cron",
        delay_seconds=None,
        max_runs=None,
        runs_done=0,
        status="active",
        pause_reason=None,
        granted_tools=[],
        max_usd_per_run=None,
        max_paid_actions=None,
        next_run_at=NOW,
        consecutive_failures=0,
        created_at=NOW,
        updated_at=NOW,
    )
    monkeypatch.setattr(agent_schedule_api, "list_schedules", lambda *_a, **_kw: [sched])
    monkeypatch.setattr(agent_schedule_api, "get_schedule", lambda *_a, **_kw: sched)

    q = AgentQuery()
    assert q.agent_status(_info()).tenant_month_usd == 1.25
    assert q.agent_tools(_info())[0].name == "list_jobs"
    assert q.agent_actions(_info(), conversation_id=cid)[0].tool == "list_jobs"
    assert q.agent_schedules(_info())[0].id == sid
    assert q.agent_schedule(_info(), id=sid).id == sid


def test_asset_channel_version_and_publication_ignore_extra_rest_fields(monkeypatch: pytest.MonkeyPatch):
    asset = Asset.of(FutureAssetOut(name="clip.mp4", size_bytes=10, tags=["sea"], license="CC0", author="Ana"))
    assert asset.name == "clip.mp4"

    ch_out = FutureChannelOut(
        id=uuid.uuid4(),
        slug="ops",
        name="Ops",
        version=1,
        youtube_channel_id=None,
        credential={"connected": False},
        config={"timezone": "UTC"},
        created_at=NOW,
        updated_at=NOW,
    )
    assert Channel.of(ch_out).slug == "ops"

    monkeypatch.setattr(
        channel_api,
        "get_channel_version",
        lambda *_a, **_kw: {"version": 1, "config": {"timezone": "UTC"}, "created_at": NOW, "future_field": "x"},
    )
    assert ChannelQuery().channel_version(_info(), id=ch_out.id, version=1).version == 1

    pub_out = FuturePublicationOut(
        id=uuid.uuid4(),
        channel_id=ch_out.id,
        job_id=None,
        platform="youtube",
        state=PublicationState.DRAFT,
        metadata={"title": "t"},
        metadata_version=1,
        artifact_sha256="a" * 64,
        approved_metadata_version=None,
        approved_at=None,
        publish_at=None,
        publish_at_local=None,
        display_timezone="UTC",
        external_video_id=None,
        post_url=None,
        has_upload_session=False,
        attempts=0,
        next_attempt_at=None,
        last_error=None,
        last_error_kind=None,
        created_at=NOW,
        updated_at=NOW,
    )
    pub = Publication.of(pub_out)
    assert pub.state == "draft" and pub.platform == "youtube" and pub.post_url is None


def test_account_costs_and_note_ignore_extra_rest_fields(monkeypatch: pytest.MonkeyPatch):
    tid = uuid.uuid4()
    acc = Account.of(
        {
            "tenant_id": str(tid),
            "name": "Acme",
            "plan": "business",
            "future_field": "x",
            "limits": {
                "monthly_render_seconds": 3600,
                "max_concurrent_jobs": 5,
                "max_video_seconds": 180,
                "max_upload_bytes": 1e9,
                "max_upload_seconds": 600,
                "max_upload_storage_bytes": 5e9,
                "future_limit": 99,
            },
            "usage": {
                "period_start": "2026-11-01",
                "period_end": "2026-12-01",
                "render_seconds_used": 10,
                "jobs_running": 0,
                "future_usage": 42,
            },
        }
    )
    assert acc.tenant_id == tid and acc.limits.monthly_render_seconds == 3600

    assert not hasattr(AgentCosts, "from_pydantic"), "AgentCosts must not use experimental all_fields=True"
    costs_out = FutureCostsOut(
        month="2026-11",
        model="m",
        price_version="v1",
        tenant_cap_usd=50.0,
        claude=FutureClaudeCosts(
            reconciled_usd=0.0,
            estimated_usd=0.0,
            charged_usd=0.0,
            reserved_for_reconciled_usd=0.0,
            model_calls=0,
            reconciled_calls=0,
            estimated_calls=0,
            uncertain_calls=0,
            refused_calls=0,
            input_tokens=0,
            output_tokens=0,
            cache_write_tokens=0,
            cache_read_tokens=0,
        ),
        provider=FutureProviderCosts(
            recorded_usd=0.0,
            jobs=0,
            jobs_with_a_record=0,
            agent_recorded_usd=0.0,
            agent_jobs=0,
            not_recorded=[],
        ),
    )
    monkeypatch.setattr(agent_cost_api, "agent_costs", lambda *_a, **_kw: costs_out)
    assert UsageQuery().agent_costs(_info(), month="2026-11").month == "2026-11"

    note = AgentNote.of(FutureNoteOut(id=uuid.uuid4(), text="short", source="user", run_id=None, created_at=NOW))
    assert note.text == "short"


def test_intel_graphql_types_ignore_extra_rest_fields():
    from datetime import date

    from video_studio.intel.outliers import OutlierCandidate
    from video_studio.intel.trends import TopicSource, TopicSuggestion

    class FutureTrendReportOut(intel_api.TrendReportOut):
        future_field: str = "added later"

    class FutureOutlierReportOut(intel_api.OutlierReportOut):
        future_field: str = "added later"

    class FutureReferenceMetadata(intel_service.ReferenceMetadata):
        future_field: str = "added later"

    class FutureResearchQuota(intel_service.ResearchQuota):
        future_field: str = "added later"

    suggestion = TopicSuggestion(
        topic="Workshop storage",
        angle="Short-form breakout (5.0x channel median views)",
        score=100.0,
        source=TopicSource(
            provider="youtube_data_api_v3",
            license_type="official_api",
            query="workshop",
            video_id="sample-0000",
            video_url="https://www.youtube.com/watch?v=sample-0000",
            title="Workshop storage",
            channel_id="ch-1",
            channel_title="Workshop Channel",
            published_at="2026-01-01T00:00:00Z",
            views=250_000,
            duration_s=90.0,
            is_short=True,
            outlier_score=5.0,
            views_per_sub=2.0,
        ),
    )
    trend = TrendReport.of(
        FutureTrendReportOut(
            id=uuid.uuid4(),
            created_at=NOW,
            generated_at=NOW.isoformat(),
            source_provider="youtube_data_api_v3",
            source_license="official_api",
            queries=("workshop",),
            channel_id=None,
            suggestions=(suggestion,),
            quota_units_used=104,
        )
    )
    assert trend.source_provider == "youtube_data_api_v3" and trend.suggestions[0].source.video_id == "sample-0000"

    cand = OutlierCandidate(
        video_id="sample-0000",
        title="Workshop storage",
        channel_id="ch-1",
        channel_title="Workshop Channel",
        views=250_000,
        duration_s=90.0,
        published_at="2026-01-01T00:00:00Z",
        query="workshop",
        is_short=True,
        channel_subscribers=100,
        channel_median_views=500.0,
        outlier_score=500.0,
        views_per_sub=2500.0,
    )
    outlier = OutlierReport.of(
        FutureOutlierReportOut(
            id=uuid.uuid4(),
            created_at=NOW,
            generated_at=NOW.isoformat(),
            queries=("workshop",),
            candidates=(cand,),
            quota_units_used=104,
        )
    )
    assert outlier.candidates[0].video_id == "sample-0000"

    ref = ReferenceMetadata.of(
        FutureReferenceMetadata(
            video_id="sample-0000",
            title="Workshop storage",
            channel_id="ch-1",
            channel_title="Workshop Channel",
            duration_s=780.0,
            views=250_000,
            likes=400,
            comments=12,
            published_at="2026-01-01T00:00:00Z",
            tags=["workshop"],
            category_id="26",
            chapters=[intel_service.Chapter(start_s=0, title="Intro")],
            channel_subscribers=123,
            channel_video_count=9,
            quota_units_used=2,
        )
    )
    assert ref.chapters[0].title == "Intro"

    quota = ResearchQuota.of(
        FutureResearchQuota(
            utc_day=date(2026, 6, 1),
            key_source="server",
            units_used=10,
            units_reserved=0,
            units_left=290,
            daily_limit=300,
        )
    )
    assert quota.units_left == 290
