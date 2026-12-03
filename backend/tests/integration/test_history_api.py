"""Conversation history (TASK-11.04): messages oldest first, paginated, each assistant message
with its citations, latencies and cost; private like the conversation itself."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import (
    AnswerOutcome,
    Message,
    MessageCitation,
    MessageRole,
    MessageStatus,
    UsageEvent,
    UsageEventType,
)
from tests.integration.api_helpers import Api, team
from tests.integration.db_helpers import add_all_and_commit
from tests.integration.factories import create_kb

pytestmark = pytest.mark.anyio

Factory = async_sessionmaker[AsyncSession]
T0 = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)


@pytest.fixture
async def world(session_factory: Factory) -> dict[str, Any]:
    t = await team(session_factory)
    t["kb"] = await create_kb(session_factory, t["org"], name="Handbook")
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


async def history(
    api: Api, world: dict[str, Any], cid: str, user: str = "member", **params: Any
) -> Any:
    query = urlencode({k: v for k, v in params.items() if v is not None})
    path = f"/orgs/{world['org'].id}/conversations/{cid}/messages"
    return await api(world[user], "GET", f"{path}?{query}" if query else path)


def message(cid: str, role: MessageRole, content: str, minutes: int, **fields: Any) -> Message:
    return Message(
        id=uuid.uuid4(),
        conversation_id=uuid.UUID(cid),
        role=role,
        content=content,
        created_at=T0 + timedelta(minutes=minutes),
        **fields,
    )


async def exchange(factory: Factory, world: dict[str, Any], cid: str) -> list[Message]:
    """A question, a cited answer with two usage events, a question with a failed answer."""
    q1 = message(cid, MessageRole.USER, "When is payday?", 0, standalone_query="When is payday?")
    a1 = message(
        cid,
        MessageRole.ASSISTANT,
        "Monthly [S1][S2].",
        1,
        answer_status=AnswerOutcome.ANSWERED,
        no_valid_citations=False,
        model="fake-llm",
        prompt_version="answer-v1",
        prompt_tokens=120,
        completion_tokens=8,
        retrieval_latency_ms=40,
        generation_latency_ms=900,
        total_latency_ms=960,
    )
    q2 = message(
        cid, MessageRole.USER, "And bonuses?", 2, standalone_query="When are bonuses paid?"
    )
    a2 = message(
        cid,
        MessageRole.ASSISTANT,
        "The answer could not be generated.",
        3,
        status=MessageStatus.FAILED,
    )
    await add_all_and_commit(factory, q1, a1, q2, a2)
    citations = [
        MessageCitation(
            message_id=a1.id,
            marker=marker,
            document_filename=name,
            page_start=page,
            page_end=page,
            section_path="Pay",
            snippet=f"From {name}",
            relevance_score=score,
        )
        for marker, name, page, score in ((2, "payroll.pdf", 4, 0.5), (1, "handbook.pdf", 2, 0.9))
    ]
    usage = [
        UsageEvent(
            organization_id=world["org"].id,
            user_id=world["member"].id,
            event_type=kind,
            provider="openai_compatible",
            model="m",
            cost_usd=Decimal(cost),
            message_id=a1.id,
        )
        for kind, cost in (
            (UsageEventType.QUERY_EMBEDDING, "0.000002"),
            (UsageEventType.LLM_COMPLETION, "0.000525"),
        )
    ]
    await add_all_and_commit(factory, *citations, *usage)
    return [q1, a1, q2, a2]


# --- the history ----------------------------------------------------------------------------


async def test_the_history_is_oldest_first_with_everything_each_message_needs(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    cid = await new_conversation(api, world)
    q1, a1, q2, a2 = await exchange(session_factory, world, cid)

    response = await history(api, world, cid)

    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [m["id"] for m in items] == [str(m.id) for m in (q1, a1, q2, a2)]
    question, answer, follow_up, failed = items
    assert (question["role"], question["content"], question["standalone_query"]) == (
        "USER",
        "When is payday?",
        "When is payday?",
    )
    assert (question["latency"], question["usage"], question["citations"]) == (None, None, [])
    assert (answer["answer_status"], answer["no_valid_citations"], answer["model"]) == (
        "ANSWERED",
        False,
        "fake-llm",
    )
    assert [c["marker"] for c in answer["citations"]] == [1, 2]  # by marker
    assert answer["citations"][0] == {
        "marker": 1,
        "document_id": None,
        "document_filename": "handbook.pdf",
        "page_start": 2,
        "page_end": 2,
        "section_path": "Pay",
        "snippet": "From handbook.pdf",
        "relevance_score": 0.9,
    }
    assert answer["latency"] == {
        "retrieval_ms": 40,
        "rerank_ms": None,
        "generation_ms": 900,
        "total_ms": 960,
    }
    assert answer["usage"] == {"prompt_tokens": 120, "completion_tokens": 8, "cost_usd": "0.000527"}
    assert follow_up["standalone_query"] == "When are bonuses paid?"
    assert (failed["status"], failed["answer_status"], failed["citations"]) == ("FAILED", None, [])
    assert failed["usage"]["cost_usd"] == "0.000000"


async def test_pages_follow_each_other_and_the_cursor_is_bound_to_the_conversation(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    cid = await new_conversation(api, world)
    other = await new_conversation(api, world)
    created = await exchange(session_factory, world, cid)
    await exchange(session_factory, world, other)

    seen: list[str] = []
    cursor = None
    while True:
        page = (await history(api, world, cid, limit=3, cursor=cursor)).json()
        seen += [m["id"] for m in page["items"]]
        if not page["has_more"]:
            break
        cursor = page["next_cursor"]
    first = (await history(api, world, cid, limit=1)).json()

    assert seen == [str(m.id) for m in created]
    replayed = await history(api, world, other, limit=1, cursor=first["next_cursor"])
    assert (replayed.status_code, replayed.json()["error"]["code"]) == (400, "INVALID_CURSOR")


async def test_a_new_conversation_has_an_empty_history(api: Api, world: dict[str, Any]) -> None:
    cid = await new_conversation(api, world)
    body = (await history(api, world, cid)).json()
    assert (body["items"], body["has_more"], body["next_cursor"]) == ([], False, None)


async def test_a_citation_without_a_document_link_still_shows_its_snapshot(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    """The API serves a citation whose document link is empty (as after the document is
    deleted; the SET NULL itself: test_chat_models.py) from its own filename and snippet."""
    cid = await new_conversation(api, world)
    await exchange(session_factory, world, cid)
    answer = (await history(api, world, cid)).json()["items"][1]
    assert {c["document_filename"] for c in answer["citations"]} == {"handbook.pdf", "payroll.pdf"}
    assert all(c["document_id"] is None for c in answer["citations"])
    assert {c["snippet"] for c in answer["citations"]} == {"From handbook.pdf", "From payroll.pdf"}


# --- privacy --------------------------------------------------------------------------------


async def test_only_the_creator_reads_the_history(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    cid = await new_conversation(api, world)
    await exchange(session_factory, world, cid)
    unknown = str(uuid.uuid4())

    for intruder in ("owner", "admin"):
        theirs = await history(api, world, cid, user=intruder)
        nothing = await history(api, world, unknown, user=intruder)
        assert (theirs.status_code, theirs.json()["error"]["code"]) == (
            404,
            "CONVERSATION_NOT_FOUND",
        )
        error = dict(theirs.json()["error"])
        missing = dict(nothing.json()["error"])
        error.pop("request_id", None)
        missing.pop("request_id", None)
        assert error == missing
    assert (await history(api, world, cid, user="outsider")).status_code in (403, 404)
    assert (
        await api(None, "GET", f"/orgs/{world['org'].id}/conversations/{cid}/messages")
    ).status_code == 401


async def test_the_cost_only_counts_this_organizations_events(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    """Usage events have no foreign key; the sum is still filtered by organization."""
    cid = await new_conversation(api, world)
    _, answer, _, _ = await exchange(session_factory, world, cid)
    stranger = await team(session_factory)
    await add_all_and_commit(
        session_factory,
        UsageEvent(
            organization_id=stranger["org"].id,
            event_type=UsageEventType.LLM_COMPLETION,
            provider="openai_compatible",
            model="m",
            cost_usd=Decimal("5"),
            message_id=answer.id,
        ),
    )
    items = (await history(api, world, cid)).json()["items"]
    assert items[1]["usage"]["cost_usd"] == "0.000527"
