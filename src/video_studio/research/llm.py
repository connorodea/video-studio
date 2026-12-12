"""OpenRouter chat calls for the research agents, with a per-job cost and time budget and per-step usage logs."""

import json
import logging
import threading
import time
from base64 import b64encode
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from video_studio.providers.base import ProviderError

if TYPE_CHECKING:
    from video_studio.providers.budget import CostBudget

log = logging.getLogger(__name__)
M = TypeVar("M", bound=BaseModel)
_RETRYABLE = frozenset({408, 429, 500, 502, 503, 504})


@dataclass
class Usage:
    step: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    seconds: float
    provider_request_id: str | None = None


@dataclass
class Budget:
    """Hard caps for one job's research/director spend and wall time.

    When `ledger` (a persistent `CostBudget`) is attached, cap checks and spent_usd read from the DB ledger
    rather than an in-memory-only counter, enforcing aggregate per-job and per-tenant caps across retries,
    restarts, and concurrent workers.
    """

    max_usd: float
    max_seconds: float
    started: float = field(default_factory=time.monotonic)
    usage: list[Usage] = field(default_factory=list)
    ledger: "CostBudget | None" = None
    _thread_state: threading.local = field(default_factory=threading.local, init=False, repr=False, compare=False)

    def _current_reserved(self) -> float:
        return float(getattr(self._thread_state, "reserved_usd", 0.0))

    def set_thread_reserved(self, usd: float) -> None:
        self._thread_state.reserved_usd = max(0.0, float(usd))

    @property
    def spent_usd(self) -> float:
        local = round(sum(u.cost_usd for u in self.usage), 6)
        if self.ledger is not None and self.ledger.persistent:
            return round(max(local, self.ledger.spent_usd), 6)
        return local

    def seconds_left(self) -> float:
        return self.max_seconds - (time.monotonic() - self.started)

    def check(self, step: str, reserve_usd: float = 0.0) -> None:
        effective = round(max(0.0, self.spent_usd - self._current_reserved()), 6)
        if effective >= self.max_usd:
            raise ProviderError(
                f"research cost cap reached before {step} (${effective:.4f} of ${self.max_usd:.2f})",
                retryable=False,
            )
        if self.ledger is not None and self.ledger.persistent and reserve_usd > 0:
            if not self.ledger.can_afford(reserve_usd):
                raise ProviderError(
                    f"cost cap reached before {step} (${self.spent_usd:.4f} of ${self.max_usd:.2f})",
                    retryable=False,
                )
        if self.seconds_left() <= 0:
            raise ProviderError(f"research time limit ({self.max_seconds:.0f}s) reached before {step}", retryable=False)

    def report(self) -> list[dict]:
        return [asdict(u) for u in self.usage]


def _unfence(text: str) -> str:
    s = text.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[1] if "\n" in s else s
        s = s[: s.rfind("```")] if "```" in s else s
    return s.strip()


class OpenRouterChat:
    def __init__(
        self,
        api_key: str,
        client: httpx.Client | None = None,
        base_url: str = "https://openrouter.ai/api/v1",
        sleep=time.sleep,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}", "X-Title": "Video Studio research"}
        self._client = client or httpx.Client()
        self._sleep = sleep

    def _call(
        self,
        step: str,
        model: str,
        messages: list[dict],
        temperature: float,
        budget: Budget,
        *,
        idempotency_key: str | None = None,
    ) -> str:
        last = "no attempt"
        headers = {**self._headers, **({"Idempotency-Key": idempotency_key} if idempotency_key else {})}
        for attempt in range(3):
            budget.check(step)
            t0 = time.monotonic()
            try:
                resp = self._client.post(
                    self._url,
                    headers=headers,
                    json={
                        "model": model,
                        "messages": messages,
                        "temperature": temperature,
                        "response_format": {"type": "json_object"},
                        "usage": {"include": True},
                    },
                    timeout=max(5.0, min(120.0, budget.seconds_left())),
                )
            except httpx.RequestError as exc:
                last = type(exc).__name__
                self._sleep(min(2**attempt, 8))
                continue
            if resp.status_code in _RETRYABLE:
                last = f"HTTP {resp.status_code}"
                self._sleep(min(2**attempt, 8))
                continue
            if resp.is_error:
                raise ProviderError(
                    f"OpenRouter responded with HTTP {resp.status_code} during {step}: {resp.text[:300]}",
                    retryable=False,
                )
            try:
                body = resp.json()
                content = body["choices"][0]["message"]["content"] or ""
            except (ValueError, KeyError, IndexError, TypeError):
                body, content = {}, ""
            usage = body.get("usage") or {}
            req_id = body.get("id") or resp.headers.get("x-request-id") or resp.headers.get("x-openrouter-request-id")
            u = Usage(
                step=step,
                model=model,
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
                cost_usd=float(usage.get("cost") or 0.0),
                seconds=round(time.monotonic() - t0, 2),
                provider_request_id=str(req_id) if req_id else None,
            )
            budget.usage.append(u)
            log.info("research llm call", extra=asdict(u))
            if content.strip():
                return content
            last = "empty completion"  # some models occasionally return nothing; retrying usually works
        raise ProviderError(f"OpenRouter failed during {step}: {last}", retryable=True)

    def structured(
        self,
        step: str,
        model: str,
        system: str,
        user: str,
        schema: type[M],
        budget: Budget,
        temperature: float = 0.2,
        images: list[bytes] | None = None,
    ) -> M:
        """One JSON call validated against `schema`; one corrective retry on invalid output.

        `images` (JPEG bytes) are sent after the text for vision models, in order."""
        content: str | list[dict] = user
        if images:
            content = [{"type": "text", "text": user}] + [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64encode(img).decode()}}
                for img in images
            ]
        messages = [{"role": "system", "content": system}, {"role": "user", "content": content}]
        content = self._call(step, model, messages, temperature, budget)
        for attempt in range(2):
            try:
                return schema.model_validate(json.loads(_unfence(content)))
            except (ValueError, ValidationError) as exc:
                log.warning("%s: reply did not validate (%s)", step, str(exc)[:600])
                if attempt == 1:
                    raise ProviderError(f"{step}: model returned invalid JSON after retry", retryable=True) from exc
                messages += [
                    {"role": "assistant", "content": content},
                    {
                        "role": "user",
                        "content": f"That reply was not valid for the schema ({str(exc)[:400]}). "
                        "Reply again with strict JSON only.",
                    },
                ]
                content = self._call(f"{step}:retry", model, messages, temperature, budget)
        raise AssertionError("unreachable")
