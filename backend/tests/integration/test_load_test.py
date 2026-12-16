"""The load test's cleanup of the server's rate-limit counters (TASK-14.05), on real Redis."""

import uuid

import pytest
import redis.asyncio as redis

from app.config import Settings
from scripts.load_test import clear_rate_limits

pytestmark = pytest.mark.anyio


async def test_only_the_runs_own_counters_are_deleted(test_settings: Settings) -> None:
    run = f"cortex:load:{uuid.uuid4().hex[:8]}"
    other = f"cortex:load:{uuid.uuid4().hex[:8]}"
    client = redis.from_url(test_settings.redis.url.get_secret_value())
    try:
        await client.set(f"{run}:ask_user_minute:a", 1)
        await client.set(f"{run}:login_ip:b", 1)
        await client.set(f"{other}:ask_user_minute:a", 1, ex=60)
        await client.set(run, 1, ex=60)  # the prefix itself is not under it

        deleted = await clear_rate_limits(test_settings, run)

        assert deleted == 2
        assert [k async for k in client.scan_iter(match=f"{run}:*")] == []
        assert await client.exists(f"{other}:ask_user_minute:a", run) == 2
        assert await clear_rate_limits(test_settings, run) == 0
    finally:
        # Everything this test wrote, also if clear_rate_limits failed to delete its part.
        await client.delete(
            f"{run}:ask_user_minute:a", f"{run}:login_ip:b", f"{other}:ask_user_minute:a", run
        )
        await client.aclose()
