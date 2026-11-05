"""Load, validate and hash the agent definition JSON."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .config import AGENT_NAME, DEFINITION_PATH
from .errors import PlannerError

# Top-level keys accepted by client.beta.agents.create(). Any other key is an error,
# so a config field is never silently dropped.
CREATE_KEYS = frozenset(
    {
        "model",
        "name",
        "instructions",
        "reasoning",
        "text",
        "tools",
        "multi_agent",
        "metadata",
        "compaction",
        "service_tier",
        "experimental",
    }
)
REQUIRED_KEYS = ("model", "instructions", "tools")


def load_definition(path: Path = DEFINITION_PATH) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise PlannerError(f"agent definition not found: {path}") from e
    except json.JSONDecodeError as e:
        raise PlannerError(f"agent definition is not valid JSON ({path}): {e}") from e
    if not isinstance(data, dict):
        raise PlannerError(f"agent definition must be a JSON object: {path}")
    if data.get("name") != AGENT_NAME:
        raise PlannerError(f"agent definition name must be {AGENT_NAME!r}, got {data.get('name')!r}")
    unknown = sorted(set(data) - CREATE_KEYS)
    if unknown:
        raise PlannerError(f"agent definition has keys the Agents API create call does not accept: {unknown}")
    missing = [k for k in REQUIRED_KEYS if k not in data]
    if missing:
        raise PlannerError(f"agent definition is missing required keys: {missing}")
    return data


def with_model(definition: dict[str, Any], model: str) -> dict[str, Any]:
    """Return a copy of the definition with its model replaced by the resolved model."""
    out = dict(definition)
    out["model"] = model
    return out


def definition_hash(definition: dict[str, Any]) -> str:
    """Stable SHA-256 over the canonical JSON form (key order does not matter)."""
    canonical = json.dumps(definition, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def create_params(definition: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in definition.items() if k in CREATE_KEYS}


def function_tool_names(definition: dict[str, Any]) -> set[str]:
    return {t["name"] for t in definition.get("tools", []) if t.get("type") == "function"}
