"""Limits on asking (TASK-11.05): questions per user per minute and per hour, failing closed
when Redis is down, and a message cap per conversation that simultaneous questions cannot
pass together. An empty knowledge base keeps these fast: each question is answered "not
found" without a model call, and still stores a question and an answer."""

import asyncio
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.rate_limit import REDIS_UNAVAILABLE_ERRORS, RateLimitPolicy
from app.models import Message, MessageStatus
from app.rag.generation.answer import AnswerGenerator
from app.rag.llm import LLMUnavailableError
from tests.integration.api_helpers import Api, team
from tests.integration.factories import create_kb

pytestmark = pytest.mark.anyio

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def world(session_factory: Factory) -> dict[str, Any]:
    t = await team(session_factory)
    t["kb"] = await create_kb(session_factory, t["org"], name="Empty")
    return t


async def new_conversation(api: Api, world: dict[str, Any], user: str = "member") -> str:
    response = await api(
        world[user],
        "POST",
        f"/orgs/{world['org'].id}/conversations",
        json={"knowledge_base_id": str(world["kb"].id)},
    )
    cid: str = response.json()["id"]
    return cid


async def ask(api: Api, world: dict[str, Any], cid: str, user: str = "member") -> Any:
    return await api(
        world[user],
        "POST",
        f"/orgs/{world['org'].id}/conversations/{cid}/messages",
        json={"content": "When is payday?"},
    )


async def stored(factory: Factory, cid: str) -> list[Message]:
    async with factory() as session:
        rows = await session.scalars(
            select(Message).where(Message.conversation_id == uuid.UUID(cid))
        )
        return list(rows.all())


def with_cap(app: FastAPI, settings: Settings, cap: int) -> None:
    app.state.settings = settings.model_copy(
        update={"chat": settings.chat.model_copy(update={"max_messages_per_conversation": cap})}
    )


# --- rate limits ----------------------------------------------------------------------------


@pytest.mark.parametrize(("policy", "window"), [("ask_user_minute", 60), ("ask_user_hour", 3600)])
async def test_questions_are_limited_per_user(
    api: Api,
    world: dict[str, Any],
    api_app: FastAPI,
    session_factory: Factory,
    policy: str,
    window: int,
) -> None:
    guard = api_app.state.rate_limits
    setattr(guard, policy, RateLimitPolicy(policy, 2, window))
    mine = await new_conversation(api, world)
    theirs = await new_conversation(api, world, user="admin")

    statuses = [(await ask(api, world, mine)).status_code for _ in range(3)]
    limited = await ask(api, world, mine)
    other_user = await ask(api, world, theirs, user="admin")

    assert statuses == [201, 201, 429]
    assert limited.json()["error"]["code"] == "RATE_LIMITED"
    assert int(limited.headers["Retry-After"]) >= 1
    assert other_user.status_code == 201  # per user
    assert len(await stored(session_factory, mine)) == 4  # refused questions are not stored


async def test_asking_fails_closed_when_redis_is_down(
    api: Api,
    world: dict[str, Any],
    api_app: FastAPI,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def down(*args: Any, **kwargs: Any) -> Any:
        raise REDIS_UNAVAILABLE_ERRORS[0]("redis is down")

    monkeypatch.setattr(api_app.state.rate_limits._limiter, "hit", down)
    cid = await new_conversation(api, world)

    response = await ask(api, world, cid)

    assert (response.status_code, response.json()["error"]["code"]) == (
        503,
        "RATE_LIMIT_UNAVAILABLE",
    )
    assert await stored(session_factory, cid) == []


def test_ask_limit_defaults(test_settings: Settings) -> None:
    defaults = Settings(_env_file=None)
    assert (
        defaults.rate_limit.ask_per_user_per_minute,
        defaults.rate_limit.ask_per_user_per_hour,
        defaults.chat.max_messages_per_conversation,
    ) == (10, 120, 200)


# --- the message cap ------------------------------------------------------------------------


async def test_a_full_conversation_refuses_new_questions(
    api: Api,
    world: dict[str, Any],
    api_app: FastAPI,
    test_settings: Settings,
    session_factory: Factory,
) -> None:
    with_cap(api_app, test_settings, 4)
    cid = await new_conversation(api, world)

    first, second, third = [await ask(api, world, cid) for _ in range(3)]

    assert [first.status_code, second.status_code] == [201, 201]
    assert (third.status_code, third.json()["error"]["code"]) == (409, "CONVERSATION_FULL")
    assert len(await stored(session_factory, cid)) == 4
    fresh = await new_conversation(api, world)
    assert (await ask(api, world, fresh)).status_code == 201  # a new conversation has room


async def test_failed_answers_count_towards_the_cap(
    api: Api,
    world: dict[str, Any],
    api_app: FastAPI,
    test_settings: Settings,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed answer is a stored message too: retries cannot grow a conversation forever.
    (The empty knowledge base never reaches the model, so the answer step is made to fail.)"""
    with_cap(api_app, test_settings, 2)
    cid = await new_conversation(api, world)

    async def failing_answer(self: Any, question: str, chunks: Any) -> Any:
        raise LLMUnavailableError("down")

    monkeypatch.setattr(AnswerGenerator, "answer", failing_answer)
    failed = await ask(api, world, cid)
    monkeypatch.undo()
    again = await ask(api, world, cid)

    assert failed.status_code == 503
    messages = sorted(await stored(session_factory, cid), key=lambda m: m.created_at)
    assert [m.status for m in messages] == [MessageStatus.COMPLETE, MessageStatus.FAILED]
    assert (again.status_code, again.json()["error"]["code"]) == (409, "CONVERSATION_FULL")


async def test_simultaneous_questions_cannot_pass_the_cap_together(
    api: Api,
    world: dict[str, Any],
    api_app: FastAPI,
    test_settings: Settings,
    session_factory: Factory,
) -> None:
    """Room for one more question, two arrive at once: the conversation row lock makes the
    second count after the first, so exactly one is accepted."""
    with_cap(api_app, test_settings, 4)
    cid = await new_conversation(api, world)
    assert (await ask(api, world, cid)).status_code == 201

    results = await asyncio.gather(ask(api, world, cid), ask(api, world, cid))

    assert sorted(r.status_code for r in results) == [201, 409]
    async with session_factory() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.conversation_id == uuid.UUID(cid))
        )
    assert count == 4
