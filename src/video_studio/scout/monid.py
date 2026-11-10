"""Monid CLI runner for scout's deep research (UPS-692).

Monid is a CLI that calls paid data endpoints (YouTube search, search-trend data, comment scrapers) with the
operator's own Monid login, so scout needs no API key for it. A call is only usable when three things hold: the CLI
exited 0, Monid's run reached COMPLETED, and the upstream provider did not reject the request. The third is not
implied by the second, so it is checked separately.

The binary is VS_MONID_BIN, or `monid` on PATH. See docs/scout/README.md.
"""

import json
import shutil
import subprocess
from collections.abc import Callable
from typing import Any

DEFAULT_WAIT_S = 60
_PROCESS_SLACK_S = 30  # the process timeout always allows the Monid wait plus this margin


class MonidError(RuntimeError):
    """Any reason a Monid call did not produce a usable result. Callers show it and carry on without that source."""


Runner = Callable[[list[str], float], tuple[int, str, str]]


def configured_binary() -> str:
    from video_studio.config import get_settings

    return (get_settings().monid_bin or "").strip() or "monid"


def available() -> bool:
    return shutil.which(configured_binary()) is not None


def build_argv(
    provider: str,
    endpoint: str,
    *,
    query: dict | None = None,
    body: dict | None = None,
    wait_s: int = DEFAULT_WAIT_S,
    binary: str = "monid",
) -> list[str]:
    """The `monid run` argv for one endpoint call. The wait is always explicit so no call can block without a bound."""
    argv = [binary, "run", "-p", provider, "-e", endpoint]
    if body is not None:
        argv += ["-i", json.dumps(body, sort_keys=True)]
    if query is not None:
        argv += ["--query", json.dumps(query, sort_keys=True)]
    argv += ["-w", str(int(wait_s)), "-j"]
    return argv


def run_subprocess(argv: list[str], timeout: float) -> tuple[int, str, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise MonidError("the Monid CLI was not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise MonidError(f"Monid did not answer within {timeout:.0f} seconds") from exc
    return done.returncode, done.stdout, done.stderr


def _find_message(node: Any, depth: int = 0) -> str | None:
    """First `message` string anywhere in a nested provider error body. Providers nest it at varying depths."""
    if depth > 4 or not isinstance(node, dict):
        return None
    value = node.get("message")
    if isinstance(value, str) and value.strip():
        return value.strip()
    for child in node.values():
        found = _find_message(child, depth + 1)
        if found:
            return found
    return None


def provider_error(envelope: dict) -> str | None:
    """The upstream provider's complaint, if it rejected the call. A COMPLETED run can still carry a 401 or 429."""
    response = envelope.get("providerResponse")
    if not isinstance(response, dict):
        return None
    try:
        status = int(response.get("httpStatus") or 0)
    except (TypeError, ValueError):
        return None
    if status < 400:
        return None
    detail = response.get("error")
    message = (_find_message(detail) or json.dumps(detail)[:200]) if detail else ""
    return f"provider returned HTTP {status}{': ' + message if message else ''}"


def parse_result(returncode: int, stdout: str, stderr: str) -> dict:
    if returncode != 0:
        lines = (stderr or stdout or "").strip().splitlines()
        raise MonidError(f"monid exited {returncode}: {lines[-1] if lines else 'no output'}")
    try:
        envelope = json.loads(stdout)
    except (json.JSONDecodeError, TypeError) as exc:
        raise MonidError("monid returned something that is not JSON") from exc
    if not isinstance(envelope, dict):
        raise MonidError("monid returned an unexpected result")
    if envelope.get("status") != "COMPLETED":
        raise MonidError(f"monid run status {envelope.get('status')!r} (expected 'COMPLETED')")
    upstream = provider_error(envelope)
    if upstream:
        raise MonidError(upstream)
    if envelope.get("output") is None:
        raise MonidError("monid result carried no output")
    return envelope


def call(
    provider: str,
    endpoint: str,
    *,
    query: dict | None = None,
    body: dict | None = None,
    wait_s: int = DEFAULT_WAIT_S,
    runner: Runner = run_subprocess,
    binary: str | None = None,
) -> Any:
    """Run one Monid endpoint and return its output. Raises MonidError with a plain reason on any failure."""
    argv = build_argv(provider, endpoint, query=query, body=body, wait_s=wait_s, binary=binary or configured_binary())
    returncode, stdout, stderr = runner(argv, float(wait_s + _PROCESS_SLACK_S))
    return parse_result(returncode, stdout, stderr)["output"]
