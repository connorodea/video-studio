"""Per-job USD budget and the fallback chains shared by the providers (P0, 2026-11-10).

A failed call is retried once when the provider says it is retryable (rate limit, outage, timeout), then the next
real provider takes the job. A chain never ends in the robot voice or the plain backgrounds: those are chosen only
by an explicit setting (see video_studio.config.service_gap).
"""

import logging
from pathlib import Path
from typing import Any

from video_studio.providers.base import MediaResult, ProviderError

log = logging.getLogger(__name__)

# Retries of a retryable failure before the next provider takes over.
RETRIES = 1


class CostBudget:
    """Running USD budget for paid media requests (Replicate, fal); charges are checked before any request is sent."""

    def __init__(self, max_usd: float) -> None:
        self._max_usd = max_usd
        self._spent_usd = 0.0

    @property
    def spent_usd(self) -> float:
        return self._spent_usd

    def can_afford(self, usd: float) -> bool:
        return self._spent_usd + usd <= self._max_usd

    def charge(self, usd: float, what: str) -> None:
        if self._spent_usd + usd > self._max_usd:
            raise ProviderError(
                f"cost budget exceeded for {what}: would spend {self._spent_usd + usd:.6f} USD"
                f" of {self._max_usd:.6f} USD",
                retryable=False,
            )
        self._spent_usd += usd


def _attempts(call, retries: int, what: str):
    """Run `call()` once, and again while it fails with a retryable ProviderError (up to `retries` more times).
    Returns (True, result) on success, or (False, last error) once a permanent failure or the last retry fails."""
    error: ProviderError | None = None
    for attempt in range(retries + 1):
        try:
            return True, call()
        except ProviderError as exc:
            error = exc
            if not exc.retryable or attempt == retries:
                break
            log.info("%s failed (%s); trying again", what, exc)
    assert error is not None
    return False, error


class FallbackMediaProvider:
    """Tries the primary provider (retrying a retryable failure), then the secondary one with identical arguments."""

    def __init__(self, primary: Any, secondary: Any, retries: int = RETRIES) -> None:
        self._primary = primary
        self._secondary = secondary
        self._retries = retries
        self.name = f"{primary.name}+{secondary.name}"

    def fetch(self, query: str, index: int, out_dir: Path, width: int, height: int) -> MediaResult:
        ok, value = _attempts(
            lambda: self._primary.fetch(query, index, out_dir, width, height),
            self._retries,
            f"primary provider {self._primary.name}",
        )
        if ok:
            return value
        log.warning(
            "primary provider %s failed (%s); falling back to %s",
            self._primary.name,
            value,
            self._secondary.name,
        )
        return self._secondary.fetch(query, index, out_dir, width, height)


class FallbackTTSProvider:
    """Narrates with the primary voice, retrying a retryable failure, then with the backup (another real voice).

    `name`, `voice` and `speed` describe the voice that actually narrated last, so the job's narration record is
    accurate after a fallback."""

    def __init__(self, primary: Any, backup: Any, retries: int = RETRIES) -> None:
        self._primary = primary
        self._backup = backup
        self._retries = retries
        self._active = primary

    @property
    def name(self) -> str:
        return self._active.name

    @property
    def voice(self) -> str | None:
        return getattr(self._active, "voice", None)

    @property
    def speed(self) -> float | None:
        return getattr(self._active, "speed", None)

    def synthesize(self, text: str, out_path: Path) -> Path:
        ok, value = _attempts(
            lambda: self._primary.synthesize(text, out_path), self._retries, f"voice {self._primary.name}"
        )
        if ok:
            self._active = self._primary
            return value
        log.warning("voice %s failed (%s); falling back to %s", self._primary.name, value, self._backup.name)
        self._active = self._backup
        ok, value = _attempts(
            lambda: self._backup.synthesize(text, out_path), self._retries, f"voice {self._backup.name}"
        )
        if ok:
            return value
        raise value
