"""The demo data plan (TASK-13.04), built in memory without a database."""

import random
import uuid
from datetime import UTC, datetime, timedelta

from app.config import Settings
from scripts.seed_demo import DAYS, Plan, build_plan

# Early in the morning: most of today's working-hours moments would be in the future.
EARLY = datetime(2026, 12, 14, 8, 10, tzinfo=UTC)
OWNER = uuid.UUID(int=1)


def plan_for(now: datetime, seed: str = "x") -> Plan:
    return build_plan(
        rng=random.Random(seed), now=now, owner_id=OWNER, settings=Settings(_env_file=None)
    )


def test_nothing_is_dated_after_now() -> None:
    plan = plan_for(EARLY)

    times = [
        row.created_at
        for rows in (plan.documents, plan.jobs, plan.conversations, plan.messages, plan.usage)
        for row in rows
    ]
    assert max(times) <= EARLY
    assert min(times) >= EARLY - timedelta(days=DAYS + 3)


def test_the_same_seed_gives_the_same_plan() -> None:
    first, second = plan_for(EARLY, "a"), plan_for(EARLY, "a")

    assert [d.filename for d in first.documents] == [d.filename for d in second.documents]
    assert [m.created_at for m in first.messages] == [m.created_at for m in second.messages]
    assert [m.id for m in first.messages] == [m.id for m in second.messages]
