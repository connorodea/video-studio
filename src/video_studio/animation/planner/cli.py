"""`au plan "<message>"`: run the content-planning agent and save its structured plan.

au plan                                  # default message, dry-run tools
au plan "Plan a 5-minute ..." --execute-tools
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import openai
from openai import AsyncOpenAI

from ..env import get as env_get
from . import config
from .definition import load_definition, with_model
from .errors import PlannerError, describe_api_error
from .models import resolve_model
from .registry import ensure_agent
from .session import run_session
from .tools import FUNCTION_NAME, make_tool_handler


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "plan"


def unique_path(directory: Path, stem: str, suffix: str) -> Path:
    """Never overwrite an earlier plan: add -2, -3 ... when the name is taken."""
    candidate = directory / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        candidate = directory / f"{stem}-{n}{suffix}"
        n += 1
    return candidate


def save_plan(output_text: str, plans_dir: Path = config.PLANS_DIR) -> Path:
    """Parse the agent's JSON answer and save it to out/plans/<slug>.json."""
    plans_dir.mkdir(parents=True, exist_ok=True)
    try:
        plan: Any = json.loads(output_text)
    except json.JSONDecodeError as e:
        raw = unique_path(plans_dir, "unparsed-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S"), ".txt")
        raw.write_text(output_text, encoding="utf-8")
        raise PlannerError(f"final answer was not valid JSON ({e}); raw text saved to {raw}") from e
    title = plan.get("video_title", "") if isinstance(plan, dict) else ""
    path = unique_path(plans_dir, slugify(str(title)), ".json")
    path.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


async def _run(message: str, execute_tools: bool) -> int:
    api_key = env_get("OPENAI_API_KEY")
    if not api_key:
        print("au plan: OPENAI_API_KEY is not set. Export it, then rerun.", file=sys.stderr)
        return 2

    client = AsyncOpenAI(api_key=api_key, project=config.PROJECT_ID, max_retries=3)
    try:
        definition = load_definition()
        model = await resolve_model(client, definition["model"], env_get(config.MODEL_OVERRIDE_ENV))
        definition = with_model(definition, model)
        agent_id = await ensure_agent(
            client,
            definition,
            cache_path=config.CACHE_PATH,
            project=config.PROJECT_ID,
        )
        mode = "EXECUTE (real pipeline)" if execute_tools else "dry run (no pipeline)"
        print(f"[tools] {FUNCTION_NAME}: {mode}", flush=True)
        handlers = {FUNCTION_NAME: make_tool_handler(execute=execute_tools)}
        print(f"[session] starting on {agent_id}, message: {message!r}", flush=True)
        answer = await run_session(client, agent_id, message, handlers)
        path = save_plan(answer)
        print(f"\n[saved] {path}", flush=True)
        return 0
    except PlannerError as e:
        print(f"au plan: {e}", file=sys.stderr)
        return 1
    except openai.OpenAIError as e:
        print(f"au plan: {describe_api_error(e)}", file=sys.stderr)
        return 1
    finally:
        await client.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="au plan",
        description="Content-planning assistant on the OpenAI Agents API. See docs/PLANNER.md.",
    )
    parser.add_argument(
        "message", nargs="?", default=config.DEFAULT_MESSAGE, help="what to plan (default: %(default)r)"
    )
    parser.add_argument(
        "--execute-tools",
        action="store_true",
        help="let the agent's video-automation tool run the real pipeline "
        "(costs money). Without it the tool only reports what would run.",
    )
    args = parser.parse_args(argv)
    return asyncio.run(_run(args.message, args.execute_tools))


if __name__ == "__main__":
    sys.exit(main())
