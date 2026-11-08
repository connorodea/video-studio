import asyncio

import pytest

from video_studio.channel_strategy import StrategyRole, run_roles_once


def test_roles_are_bounded_and_failures_do_not_disclose_details():
    async def scenario():
        active = peak = 0

        async def runner(role):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.001)
                if role == StrategyRole.REWRITE:
                    raise RuntimeError("private details")
                return role.value
            finally:
                active -= 1

        results = await run_roles_once(runner, concurrency=2)
        assert peak <= 2
        assert [r.role for r in results] == list(StrategyRole)
        assert results[2].status == "failed" and results[2].output is None
        assert all(r.status == "succeeded" for i, r in enumerate(results) if i != 2)

    asyncio.run(scenario())


def test_timeout_and_invalid_configuration():
    async def slow(_role):
        await asyncio.sleep(1)
        return "late"

    async def scenario():
        results = await run_roles_once(slow, timeout_s=0.001)
        assert all(r.status == "timed_out" for r in results)
        with pytest.raises(ValueError):
            await run_roles_once(slow, concurrency=0)

    asyncio.run(scenario())


def test_parent_cancellation_cancels_active_role():
    async def scenario():
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def runner(_role):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        task = asyncio.create_task(run_roles_once(runner, concurrency=1))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stopped.is_set()

    asyncio.run(scenario())
