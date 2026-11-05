"""Error types and plain-language messages for planner failures."""

from __future__ import annotations

import openai


class PlannerError(Exception):
    """A planner failure with a message that is safe to print as-is."""


class ToolArgumentError(PlannerError):
    """The agent sent function-tool arguments that do not match the tool schema."""


def describe_api_error(exc: BaseException) -> str:
    """Return a one-line, actionable description of an OpenAI SDK error."""
    if isinstance(exc, openai.AuthenticationError):
        return (
            "authentication failed (401): OPENAI_API_KEY is missing, wrong, or revoked. "
            "Check it with `zsh -ic 'echo ${OPENAI_API_KEY:+set}'`."
        )
    if isinstance(exc, openai.PermissionDeniedError):
        return (
            "permission denied (403): this key cannot use the Agents API or this project. "
            "Check the key's project and its Agents permissions."
        )
    if isinstance(exc, openai.NotFoundError):
        return f"not found (404): {exc}"
    if isinstance(exc, openai.RateLimitError):
        return "rate limited (429) even after SDK retries. Wait a few minutes, then rerun."
    if isinstance(exc, openai.BadRequestError):
        text = str(exc)
        if "model" in text.lower():
            return f"invalid model (400): {text}"
        return f"request rejected (400): {text}"
    if isinstance(exc, openai.APITimeoutError):
        return "network timeout talking to api.openai.com. Check the connection and rerun."
    if isinstance(exc, openai.APIConnectionError):
        return f"network error talking to api.openai.com: {exc}. Check the connection and rerun."
    if isinstance(exc, openai.InternalServerError):
        return f"OpenAI server error ({exc.status_code}) after SDK retries. Rerun later."
    if isinstance(exc, openai.APIStatusError):
        return f"API error ({exc.status_code}): {exc}"
    if isinstance(exc, openai.APIError):
        return f"API error: {exc}"
    return f"unexpected error: {exc}"
