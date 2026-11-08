"""In-process coordination primitive for channel strategist roles.

This does not start background jobs, grant tools, call a model, persist runs,
or provide worker recovery. A caller must enforce tenant access and budgets.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum


class StrategyRole(StrEnum):
    AUDIT = "audit"
    BENCHMARK = "benchmark"
    REWRITE = "rewrite"
    CONNECTIONS = "connections"
    MEMORY = "memory"
    ALERTS = "alerts"


@dataclass(frozen=True)
class RoleResult:
    role: StrategyRole
    status: str
    output: str | None = None


async def run_roles_once(
    run_role: Callable[[StrategyRole], Awaitable[str]], *, concurrency: int = 2, timeout_s: float = 30
) -> tuple[RoleResult, ...]:
    """Run one bounded in-process batch, returning results in stable role order.

    Individual failures are sanitized. Parent cancellation propagates and
    cancels child work. This function alone is not a durable job system.
    """
    if type(concurrency) is not int or not 1 <= concurrency <= len(StrategyRole):
        raise ValueError("invalid concurrency")
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not 0 < timeout_s <= 120:
        raise ValueError("invalid timeout")
    gate = asyncio.Semaphore(concurrency)

    async def one(role: StrategyRole) -> RoleResult:
        async with gate:
            try:
                output = await asyncio.wait_for(run_role(role), timeout=timeout_s)
                if not isinstance(output, str) or len(output) > 20_000:
                    return RoleResult(role, "invalid_output")
                return RoleResult(role, "succeeded", output)
            except TimeoutError:
                return RoleResult(role, "timed_out")
            except Exception:
                return RoleResult(role, "failed")

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(one(role)) for role in StrategyRole]
    return tuple(task.result() for task in tasks)
