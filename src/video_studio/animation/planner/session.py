"""Start one session on a reusable agent and stream its events to the terminal."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from typing import Any, TextIO

import openai
from openai.lib.beta.agents import AgentTurnResultError

from .config import ENVIRONMENT
from .errors import PlannerError, describe_api_error


class EventPrinter:
    """Writes session events as they arrive. Answer text and summaries go to stdout;
    errors go to stderr so they stay visible when stdout is piped."""

    def __init__(self, out: TextIO = sys.stdout, err: TextIO = sys.stderr) -> None:
        self.out = out
        self.err = err
        self._in_reasoning = False
        self._in_text = False

    def _line(self, text: str) -> None:
        if self._in_text:
            self.out.write("\n")
            self._in_text = False
        self.out.write(text + "\n")
        self.out.flush()

    def handle(self, event: Any) -> None:
        kind = getattr(event, "type", "")
        if kind == "agent.session.created":
            session = getattr(event, "session", None)
            self._line(f"[session] created {getattr(session, 'id', '')}".rstrip())
        elif kind.startswith("agent.session.environment."):
            self._line(f"[env] {kind.rsplit('.', 1)[-1]}")
        elif kind == "agent.session.turn.created":
            self._line("[turn] started")
        elif kind == "agent.session.turn.reasoning_summary_text.delta":
            if not self._in_reasoning:
                self._line("[reasoning]")
                self._in_reasoning = True
            self.out.write(event.delta)
            self.out.flush()
        elif kind == "agent.session.turn.reasoning_summary_text.done":
            if self._in_reasoning:
                self.out.write("\n")
                self._in_reasoning = False
        elif kind == "agent.session.turn.output_text.delta":
            if not self._in_text:
                self._line("[answer]")
                self._in_text = True
            self.out.write(event.delta)
            self.out.flush()
        elif kind == "agent.session.turn.output_text.done":
            if self._in_text:
                self.out.write("\n")
                self._in_text = False
        elif kind == "agent.session.turn.item.added":
            self._item_added(event.item)
        elif kind == "agent.session.turn.item.done":
            self._item_done(event.item)
        elif kind == "agent.session.requires_action":
            self._line("[action] session requires a tool result")
        elif kind == "agent.session.idle":
            self._line("[session] idle")
        elif kind == "error":
            self._error(getattr(event, "error", None) or "unknown error")
        elif kind in ("agent.session.turn.failed", "agent.session.turn.cancelled", "agent.session.failed"):
            self._error(f"{kind}{self._failure_detail(event)}")
        elif kind == "agent.session.turn.completed":
            self._line("[turn] completed")

    @staticmethod
    def _failure_detail(event: Any) -> str:
        turn = getattr(event, "turn", None)
        err = getattr(turn, "error", None) or getattr(event, "error", None)
        if not err:
            return ""
        return f": {getattr(err, 'message', err)}"

    def _error(self, error: Any) -> None:
        message = getattr(error, "message", None) or str(error)
        code = getattr(error, "code", None)
        if self._in_text:
            self.out.write("\n")
            self._in_text = False
        prefix = f"{code}: " if code else ""
        self.err.write(f"[error] {prefix}{message}\n")
        self.err.flush()

    def _item_added(self, item: Any) -> None:
        kind = getattr(item, "type", "")
        if kind == "function_call":
            self._line(f"[tool call] {item.name}({_short_json(item.arguments)})")
        elif kind == "web_search_call":
            self._line(f"[web search] started {_describe_search(item)}".rstrip())

    def _item_done(self, item: Any) -> None:
        kind = getattr(item, "type", "")
        if kind == "function_call":
            self._line(f"[tool call done] {item.name} status={item.status}")
        elif kind == "web_search_call":
            self._line(f"[web search] {item.status} {_describe_search(item)}".rstrip())
        elif kind == "function_call_output":
            error = getattr(item, "error", None)
            self._line(f"[tool output] status={item.status}" + (f" error={error}" if error else ""))


def _short_json(value: Any, limit: int = 300) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + "..."


def _describe_search(item: Any) -> str:
    action = getattr(item, "action", None)
    if action is None:
        return ""
    query = getattr(action, "query", None)
    if query:
        return f"query={query!r}"
    url = getattr(action, "url", None)
    return f"url={url}" if url else ""


async def run_session(
    client: Any,
    agent_id: str,
    message: str,
    handlers: Mapping[str, Any],
    printer: EventPrinter | None = None,
) -> str:
    """Create a session on `agent_id`, send `message`, stream events, return the final answer text.

    The SDK dispatches function calls to `handlers` and submits their results itself.
    Raises PlannerError on a failed, cancelled or unreachable session.
    """
    printer = printer or EventPrinter()
    try:
        stream = await client.beta.agents.sessions.create(
            agent_id=agent_id,
            environment=ENVIRONMENT,
            input=message,
            stream=True,
            tool_handlers=dict(handlers),
        )
    except openai.OpenAIError as e:
        raise PlannerError(describe_api_error(e)) from e

    try:
        async with stream:
            stream.with_result_collection()
            async for event in stream:
                printer.handle(event)
            result = await stream.get_final_result()
    except AgentTurnResultError as e:  # turn failed, cancelled, or needs action
        raise PlannerError(f"session did not produce a successful answer: {e}") from e
    except openai.OpenAIError as e:
        raise PlannerError(describe_api_error(e)) from e

    return result.output_text
