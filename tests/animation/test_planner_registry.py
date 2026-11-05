"""Agent definition hashing, loading and the reusable-agent cache. OpenAI client is mocked."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx2
import openai
import pytest

from video_studio.animation.planner import config
from video_studio.animation.planner.definition import (
    create_params,
    definition_hash,
    load_definition,
    with_model,
)
from video_studio.animation.planner.errors import PlannerError
from video_studio.animation.planner.registry import ensure_agent, load_cache


def _client(create_ids=("agent_A",), retrieve=None):
    agents = MagicMock()
    ids = list(create_ids)
    agents.create = AsyncMock(side_effect=lambda **kw: SimpleNamespace(id=ids.pop(0), created_at=1))
    agents.retrieve = AsyncMock(side_effect=retrieve) if retrieve else AsyncMock(return_value=None)
    return SimpleNamespace(beta=SimpleNamespace(agents=agents))


def _definition(instructions="v1"):
    d = load_definition()
    d["instructions"] = instructions
    return d


def _raise_not_found(*_args, **_kwargs):
    request = httpx2.Request("GET", "https://api.openai.com/v1/agents/x")
    raise openai.NotFoundError("gone", response=httpx2.Response(404, request=request), body=None)


def test_shipped_definition_loads_and_matches_name():
    d = load_definition()
    assert d["name"] == config.AGENT_NAME
    assert d["model"] == "gpt-6-luna"
    assert {t["name"] for t in d["tools"] if t["type"] == "function"} == {"faceless_youtube_video_automation"}


def test_hash_is_stable_and_ignores_key_order():
    a = {"x": 1, "y": {"b": 2, "a": 1}}
    b = {"y": {"a": 1, "b": 2}, "x": 1}
    assert definition_hash(a) == definition_hash(b)


def test_hash_changes_when_definition_changes():
    assert definition_hash(_definition("v1")) != definition_hash(_definition("v2"))


def test_unknown_key_is_rejected(tmp_path):
    d = load_definition()
    d["surprise"] = True
    path = tmp_path / "def.json"
    path.write_text(json.dumps(d))
    with pytest.raises(PlannerError, match="surprise"):
        load_definition(path)


def test_wrong_name_is_rejected(tmp_path):
    d = load_definition()
    d["name"] = "Other"
    path = tmp_path / "def.json"
    path.write_text(json.dumps(d))
    with pytest.raises(PlannerError, match="name must be"):
        load_definition(path)


def test_create_params_keeps_only_create_keys():
    params = create_params(with_model(load_definition(), "gpt-x"))
    assert params["model"] == "gpt-x"
    assert "name" in params and "tools" in params


def test_first_run_creates_and_caches(tmp_path):
    cache = tmp_path / "planner_agent.json"
    client = _client(("agent_A",))
    d = _definition()
    first = asyncio.run(ensure_agent(client, d, cache_path=cache, project="p"))
    second = asyncio.run(ensure_agent(client, d, cache_path=cache, project="p"))
    assert first == second == "agent_A"
    assert client.beta.agents.create.await_count == 1
    stored = load_cache(cache)["agents"][definition_hash(d)]
    assert stored["agent_id"] == "agent_A" and stored["project"] == "p"


def test_changed_definition_creates_new_version_and_keeps_old(tmp_path):
    cache = tmp_path / "planner_agent.json"
    client = _client(("agent_A", "agent_B"))
    old, new = _definition("v1"), _definition("v2")
    assert asyncio.run(ensure_agent(client, old, cache_path=cache, project="p")) == "agent_A"
    assert asyncio.run(ensure_agent(client, new, cache_path=cache, project="p")) == "agent_B"
    assert client.beta.agents.create.await_count == 2
    agents = load_cache(cache)["agents"]
    assert set(agents) == {definition_hash(old), definition_hash(new)}
    # the earlier version is still reusable without a new create
    assert asyncio.run(ensure_agent(client, old, cache_path=cache, project="p")) == "agent_A"
    assert client.beta.agents.create.await_count == 2


def test_deleted_server_agent_is_recreated(tmp_path):
    cache = tmp_path / "planner_agent.json"
    d = _definition()
    asyncio.run(ensure_agent(_client(("agent_A",)), d, cache_path=cache, project="p"))
    client = _client(("agent_C",), retrieve=_raise_not_found)
    assert asyncio.run(ensure_agent(client, d, cache_path=cache, project="p")) == "agent_C"
    assert load_cache(cache)["agents"][definition_hash(d)]["agent_id"] == "agent_C"


def test_cache_from_another_project_is_not_reused(tmp_path):
    cache = tmp_path / "planner_agent.json"
    d = _definition()
    asyncio.run(ensure_agent(_client(("agent_A",)), d, cache_path=cache, project="other"))
    client = _client(("agent_B",))
    assert asyncio.run(ensure_agent(client, d, cache_path=cache, project="p")) == "agent_B"


def test_corrupt_cache_is_reported_not_overwritten(tmp_path):
    cache = tmp_path / "planner_agent.json"
    cache.write_text("{not json")
    with pytest.raises(PlannerError, match="corrupt"):
        load_cache(cache)
    assert cache.read_text() == "{not json"
