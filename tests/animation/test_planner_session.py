"""Model check, session streaming, error handling, plan saving and the `au plan` hook.
The OpenAI client is a mock; no network is used."""

from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx2
import openai
import pytest
from openai.lib.beta.agents import AgentTurnResultError

from video_studio.animation import cli as au_cli
from video_studio.animation.planner import cli as planner_cli
from video_studio.animation.planner.errors import PlannerError
from video_studio.animation.planner.models import resolve_model
from video_studio.animation.planner.session import EventPrinter, run_session

# ---------- helpers ----------


class _AsyncModels:
    def __init__(self, ids):
        self._ids = ids

    def __aiter__(self):
        async def gen():
            for model_id in self._ids:
                yield SimpleNamespace(id=model_id)

        return gen()


def _client_with_models(ids):
    return SimpleNamespace(models=MagicMock(list=MagicMock(return_value=_AsyncModels(ids))))


class _FakeStream:
    """Stands in for AsyncAgentSessionEventStream: async context manager + async iterator."""

    def __init__(self, events, final_text="", error_at_end=None):
        self._events = list(events)
        self._final_text = final_text
        self._error_at_end = error_at_end
        self.collected = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def with_result_collection(self):
        self.collected = True
        return self

    def __aiter__(self):
        async def gen():
            for event in self._events:
                yield event
            if self._error_at_end is not None:
                raise self._error_at_end

        return gen()

    async def get_final_result(self):
        return SimpleNamespace(output_text=self._final_text)


def _client_with_stream(stream):
    sessions = MagicMock()
    sessions.create = AsyncMock(return_value=stream)
    return SimpleNamespace(beta=SimpleNamespace(agents=SimpleNamespace(sessions=sessions)))


def ev(kind, **fields):
    return SimpleNamespace(type=kind, **fields)


def _sample_events():
    return [
        ev("agent.session.created", session=SimpleNamespace(id="sess_1")),
        ev("agent.session.environment.connected"),
        ev("agent.session.turn.created", turn=SimpleNamespace(id="turn_1")),
        ev("agent.session.turn.reasoning_summary_text.delta", delta="Weighing the niche."),
        ev("agent.session.turn.reasoning_summary_text.done"),
        ev(
            "agent.session.turn.item.added",
            item=SimpleNamespace(
                type="web_search_call", status="in_progress", action=SimpleNamespace(query="faceless niches")
            ),
        ),
        ev(
            "agent.session.turn.item.done",
            item=SimpleNamespace(
                type="web_search_call", status="completed", action=SimpleNamespace(query="faceless niches")
            ),
        ),
        ev(
            "agent.session.turn.item.added",
            item=SimpleNamespace(
                type="function_call",
                name="faceless_youtube_video_automation",
                arguments={"video_topic": "letting go"},
                status="in_progress",
            ),
        ),
        ev(
            "agent.session.turn.item.done",
            item=SimpleNamespace(type="function_call", name="faceless_youtube_video_automation", status="completed"),
        ),
        ev("agent.session.turn.output_text.delta", delta="Hel"),
        ev("agent.session.turn.output_text.delta", delta="lo"),
        ev("agent.session.turn.output_text.done"),
        ev("agent.session.turn.completed"),
        ev("agent.session.idle"),
    ]


# ---------- model check ----------


def test_wanted_model_listed_is_used(capsys):
    client = _client_with_models(["gpt-6-luna", "gpt-5.5"])
    assert asyncio.run(resolve_model(client, "gpt-6-luna", None)) == "gpt-6-luna"


def test_missing_model_without_override_fails_and_lists_gpt_models(capsys):
    client = _client_with_models(["gpt-5.5", "gpt-4o", "dall-e-3"])
    with pytest.raises(PlannerError, match="AU_PLANNER_MODEL"):
        asyncio.run(resolve_model(client, "gpt-6-luna", None))
    err = capsys.readouterr().err
    assert "gpt-5.5" in err and "gpt-4o" in err and "dall-e-3" not in err


def test_missing_model_with_listed_override_is_used_loudly(capsys):
    client = _client_with_models(["gpt-5.5"])
    assert asyncio.run(resolve_model(client, "gpt-6-luna", "gpt-5.5")) == "gpt-5.5"
    assert "WARNING" in capsys.readouterr().err


def test_override_that_is_not_listed_fails(capsys):
    client = _client_with_models(["gpt-5.5"])
    with pytest.raises(PlannerError, match="not listed either"):
        asyncio.run(resolve_model(client, "gpt-6-luna", "gpt-nope"))


# ---------- session streaming ----------


def test_session_streams_events_and_returns_final_text(capsys):
    stream = _FakeStream(_sample_events(), final_text='{"video_title": "x"}')
    client = _client_with_stream(stream)
    out = io.StringIO()
    handlers = {"faceless_youtube_video_automation": lambda args: {"ok": True}}

    text = asyncio.run(run_session(client, "agent_1", "hello", handlers, EventPrinter(out, io.StringIO())))

    shown = out.getvalue()
    assert text == '{"video_title": "x"}'
    assert "[session] created sess_1" in shown
    assert "Weighing the niche." in shown
    assert "[web search] started query='faceless niches'" in shown
    assert "[web search] completed query='faceless niches'" in shown
    assert "[tool call] faceless_youtube_video_automation" in shown
    assert "Hello" in shown
    assert stream.collected is True


def test_session_is_created_with_agent_id_no_sandbox_and_tool_handlers():
    stream = _FakeStream([], final_text="{}")
    client = _client_with_stream(stream)
    handler = AsyncMock()
    asyncio.run(
        run_session(
            client,
            "agent_1",
            "plan it",
            {"faceless_youtube_video_automation": handler},
            EventPrinter(io.StringIO(), io.StringIO()),
        )
    )
    kwargs = client.beta.agents.sessions.create.await_args.kwargs
    assert kwargs["agent_id"] == "agent_1"
    assert kwargs["environment"] == {"type": "none"}
    assert kwargs["input"] == "plan it"
    assert kwargs["stream"] is True
    assert set(kwargs["tool_handlers"]) == {"faceless_youtube_video_automation"}


def test_error_event_goes_to_stderr():
    stream = _FakeStream([ev("error", error=SimpleNamespace(code="server_error", message="boom"))], "")
    client = _client_with_stream(stream)
    err = io.StringIO()
    asyncio.run(run_session(client, "agent_1", "hi", {}, EventPrinter(io.StringIO(), err)))
    assert "[error] server_error: boom" in err.getvalue()


def test_failed_turn_raises_planner_error():
    failure = AgentTurnResultError("failed", turn=None, session_id="sess_1", messages=[], required_actions=[])
    stream = _FakeStream([], final_text="", error_at_end=None)
    stream.get_final_result = AsyncMock(side_effect=failure)
    client = _client_with_stream(stream)
    with pytest.raises(PlannerError, match="did not produce a successful answer"):
        asyncio.run(run_session(client, "agent_1", "hi", {}, EventPrinter(io.StringIO(), io.StringIO())))


def test_connection_drop_mid_stream_is_a_clear_network_error():
    request = httpx2.Request("POST", "https://api.openai.com/v1/agents/sessions")
    drop = openai.APIConnectionError(request=request)
    stream = _FakeStream([ev("agent.session.created", session_id="s")], error_at_end=drop)
    client = _client_with_stream(stream)
    with pytest.raises(PlannerError, match="network error"):
        asyncio.run(run_session(client, "agent_1", "hi", {}, EventPrinter(io.StringIO(), io.StringIO())))


def test_auth_error_on_create_is_plain_english():
    request = httpx2.Request("POST", "https://api.openai.com/v1/agents/sessions")
    auth = openai.AuthenticationError("bad key", response=httpx2.Response(401, request=request), body=None)
    sessions = MagicMock()
    sessions.create = AsyncMock(side_effect=auth)
    client = SimpleNamespace(beta=SimpleNamespace(agents=SimpleNamespace(sessions=sessions)))
    with pytest.raises(PlannerError, match="OPENAI_API_KEY"):
        asyncio.run(run_session(client, "agent_1", "hi", {}, EventPrinter(io.StringIO(), io.StringIO())))


# ---------- saving the plan and CLI ----------


def test_save_plan_uses_slug_and_never_overwrites(tmp_path):
    answer = json.dumps({"video_title": "Letting Go: The 10-Minute Story!", "video_script": "x" * 12})
    first = planner_cli.save_plan(answer, plans_dir=tmp_path)
    second = planner_cli.save_plan(answer, plans_dir=tmp_path)
    assert first.name == "letting-go-the-10-minute-story.json"
    assert second.name == "letting-go-the-10-minute-story-2.json"
    assert json.loads(first.read_text())["video_title"].startswith("Letting Go")


def test_non_json_answer_is_saved_raw_and_reported(tmp_path):
    with pytest.raises(PlannerError, match="not valid JSON"):
        planner_cli.save_plan("not json at all", plans_dir=tmp_path)
    raw = list(tmp_path.glob("unparsed-*.txt"))
    assert len(raw) == 1 and raw[0].read_text() == "not json at all"


def test_missing_api_key_exits_2_without_calling_the_api(monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert planner_cli.main([]) == 2
    assert "OPENAI_API_KEY is not set" in capsys.readouterr().err


def test_au_plan_hook_dispatches_to_the_planner(monkeypatch):
    seen = {}

    def fake_plan_main(argv):
        seen["argv"] = argv
        return 7

    monkeypatch.setattr(planner_cli, "main", fake_plan_main)
    assert au_cli.main(["plan", "a topic", "--execute-tools"]) == 7
    assert seen["argv"] == ["a topic", "--execute-tools"]
