"""Reusable-agent registry: create once per definition hash, reuse while unchanged.

Cache file (~/.config/animationunlimited/planner_agent.json):
    {"version": 1, "agents": {"<sha256 of definition>": {"agent_id": ..., "project": ...,
                                                          "model": ..., "created_at": ...}}}
The Agents API has no version resource: a changed definition is a new hash, so it creates
a new agent and leaves the earlier agent (and its sessions) untouched.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import openai

from .definition import create_params, definition_hash
from .errors import PlannerError

CACHE_VERSION = 1


def load_cache(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": CACHE_VERSION, "agents": {}}
    except json.JSONDecodeError as e:
        raise PlannerError(f"agent cache is corrupt, fix or move it aside: {path} ({e})") from e
    if not isinstance(data, dict) or not isinstance(data.get("agents"), dict):
        raise PlannerError(f"agent cache has an unexpected shape: {path}")
    return data


def save_cache(path: Path, cache: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".planner_agent.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)  # atomic on the same filesystem


async def ensure_agent(client: Any, definition: dict[str, Any], *, cache_path: Path, project: str) -> str:
    """Return an agent ID for this exact definition, creating one only when needed."""
    key = definition_hash(definition)
    cache = load_cache(cache_path)
    entry = cache["agents"].get(key)
    if entry and entry.get("project") == project:
        try:
            await client.beta.agents.retrieve(entry["agent_id"])
            print(f"[agent] reusing {entry['agent_id']} (definition {key[:12]})", flush=True)
            return entry["agent_id"]
        except openai.NotFoundError:
            print(
                f"[agent] cached {entry['agent_id']} no longer exists on the server; creating a new one",
                file=sys.stderr,
                flush=True,
            )
    elif cache["agents"]:
        print(f"[agent] definition changed (new hash {key[:12]}); creating a new agent version", flush=True)

    agent = await client.beta.agents.create(**create_params(definition))
    cache["agents"][key] = {
        "agent_id": agent.id,
        "project": project,
        "model": definition["model"],
        "created_at": getattr(agent, "created_at", None),
    }
    cache["version"] = CACHE_VERSION
    save_cache(cache_path, cache)
    print(f"[agent] created {agent.id} (definition {key[:12]}), cached in {cache_path}", flush=True)
    return agent.id
