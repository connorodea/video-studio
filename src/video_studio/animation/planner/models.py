"""Check that the requested model is visible to this project before using it."""

from __future__ import annotations

import sys
from typing import Any

from .errors import PlannerError


async def list_model_ids(client: Any) -> list[str]:
    ids: list[str] = []
    async for model in client.models.list():
        ids.append(model.id)
    return sorted(ids)


async def resolve_model(client: Any, wanted: str, override: str | None) -> str:
    """Return `wanted` if listed. Otherwise use `override` (AU_PLANNER_MODEL) if listed, loudly.

    Never swaps silently: every substitution is printed, and without an override it fails.
    """
    available = await list_model_ids(client)
    if wanted in available:
        print(f"[model] {wanted} is available to this project", flush=True)
        return wanted

    gpt = [m for m in available if m.startswith("gpt")]
    listing = ", ".join(gpt) if gpt else "(no gpt models listed for this key/project)"
    print(
        f"[model] {wanted!r} is NOT listed for this project.\n[model] available gpt models: {listing}",
        file=sys.stderr,
        flush=True,
    )

    if not override:
        raise PlannerError(
            f"model {wanted!r} is not available. Set AU_PLANNER_MODEL to one of the gpt models above "
            "to run with it explicitly."
        )
    if override not in available:
        raise PlannerError(
            f"model {wanted!r} is not available and AU_PLANNER_MODEL={override!r} is not listed either. "
            f"Available gpt models: {listing}"
        )
    print(
        f"[model] WARNING: running with AU_PLANNER_MODEL={override!r} instead of {wanted!r} (explicit override)",
        file=sys.stderr,
        flush=True,
    )
    return override
