"""Asking in a conversation (TASK-11.02), end to end: real retrieval (models, Qdrant,
PostgreSQL), the scripted fake LLM, and every row it writes."""

import json
import re
import uuid
from collections.abc import AsyncIterator, Sequence
from decimal import Decimal
from typing import Any

import pytest
import structlog
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import (
    AnswerOutcome,
    Conversation,
    Message,
    MessageCitation,
    MessageRole,
    MessageStatus,
    UsageEvent,
    UsageEventType,
)
from app.rag.generation.prompts import NOT_FOUND_ANSWER
from app.rag.llm import ChatMessage, FakeLLM, LLMRequestError, LLMUnavailableError
from app.services.ask import FAILED_ANSWER
from tests.integration.api_helpers import Api, team
from tests.integration.conftest import drop_collections
from tests.integration.db_helpers import add_all_and_commit
from tests.integration.factories import create_kb
from tests.integration.test_search_api import PASSAGES, index_passage

pytestmark = pytest.mark.anyio

Factory = async_sessionmaker[AsyncSession]
QUESTION = "When are salaries paid?"


@pytest.fixture
async def world(
    session_factory: Factory, api_app: FastAPI, test_settings: Settings
) -> AsyncIterator[dict[str, Any]]:
    t = await team(session_factory)
    t["kb"] = await create_kb(session_factory, t["org"], name="Handbook")
    for name, text in PASSAGES.items():
        await index_passage(session_factory, api_app, t["kb"], name, text)
    t["llm"] = api_app.state.llm
    try:
        yield t
    finally:
        await drop_collections(test_settings)


def llm(world: dict[str, Any]) -> FakeLLM:
    fake: FakeLLM = world["llm"]
    return fake


async def conversation(api: Api, world: dict[str, Any], user: str = "member", **body: Any) -> str:
    response = await api(
        world[user],
        "POST",
        f"/orgs/{world['org'].id}/conversations",
        json={"knowledge_base_id": str(world["kb"].id), **body},
    )
    assert response.status_code == 201, response.text
    conversation_id: str = response.json()["id"]
    return conversation_id


async def ask(
    api: Api, world: dict[str, Any], cid: str, content: str, user: str = "member", **extra: Any
) -> Any:
    return await api(
        world[user],
        "POST",
        f"/orgs/{world['org'].id}/conversations/{cid}/messages",
        json={"content": content, **extra},
    )


def cite(filename: str, text: str = "Salaries are paid on the last working day") -> Any:
    """An answer that cites whichever label the prompt gave ``filename``."""

    def respond(messages: Sequence[ChatMessage]) -> str:
        found = re.search(
            rf'<source id="S(\d+)" file="{re.escape(filename)}"', messages[-1].content
        )
        assert found, "the source was not in the prompt"
        return f"{text} [S{found.group(1)}]."

    return respond


async def rows(factory: Factory, model: Any, *conditions: Any) -> list[Any]:
    async with factory() as session:
        return list((await session.scalars(select(model).where(*conditions))).all())


# --- a grounded answer ----------------------------------------------------------------------


async def test_a_first_question_is_answered_with_citations_and_everything_is_recorded(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    cid = await conversation(api, world)
    llm(world).queue(cite("payroll.pdf"))

    response = await ask(api, world, cid, f"  {QUESTION}  ")

    assert response.status_code == 201, response.text
    body = response.json()
    user, assistant = body["user_message"], body["assistant_message"]
    assert (user["role"], user["content"], user["standalone_query"]) == ("USER", QUESTION, QUESTION)
    assert (user["latency"], user["usage"], user["answer_status"]) == (None, None, None)
    assert assistant["role"] == "ASSISTANT"
    assert assistant["status"] == "COMPLETE"
    assert assistant["answer_status"] == "ANSWERED"
    assert assistant["no_valid_citations"] is False
    assert re.fullmatch(
        r"Salaries are paid on the last working day \[S\d\]\.", assistant["content"]
    )
    [citation] = assistant["citations"]
    assert citation["document_filename"] == "payroll.pdf"
    assert citation["snippet"] == PASSAGES["payroll"]
    assert (citation["page_start"], citation["page_end"], citation["section_path"]) == (
        1,
        1,
        "Policies",
    )
    assert (assistant["model"], assistant["prompt_version"]) == ("fake-llm", "answer-v1")
    latency = assistant["latency"]
    assert latency["total_ms"] >= latency["retrieval_ms"] >= 0
    assert latency["generation_ms"] == 0  # the fake's
    assert latency["rerank_ms"] is None  # reranking is off
    assert assistant["usage"]["cost_usd"] == "0.000000"  # local embedding + fake model
    assert assistant["usage"]["prompt_tokens"] > 0

    assert len(llm(world).calls) == 1  # first turn: no rewrite, just the answer
    [stored_conversation] = await rows(
        session_factory, Conversation, Conversation.id == uuid.UUID(cid)
    )
    assert stored_conversation.title == QUESTION  # named after its first question
    messages = await rows(session_factory, Message, Message.conversation_id == uuid.UUID(cid))
    assert sorted(m.role for m in messages) == [MessageRole.ASSISTANT, MessageRole.USER]
    stored = next(m for m in messages if m.role is MessageRole.ASSISTANT)
    assert (stored.answer_status, stored.no_valid_citations) == (AnswerOutcome.ANSWERED, False)
    trace = json.dumps(stored.retrieval_trace)
    assert all(text not in trace for text in PASSAGES.values())  # ids and scores, no text
    assert QUESTION not in trace
    assert stored.retrieval_trace is not None
    assert stored.retrieval_trace["chunks"]
    assert stored.retrieval_trace["condensed"] is False
    [stored_citation] = await rows(
        session_factory, MessageCitation, MessageCitation.message_id == stored.id
    )
    assert stored_citation.document_filename == "payroll.pdf"
    usage = await rows(session_factory, UsageEvent, UsageEvent.message_id == stored.id)
    assert sorted(e.event_type for e in usage) == [
        UsageEventType.LLM_COMPLETION,
        UsageEventType.QUERY_EMBEDDING,
    ]
    assert all(
        e.user_id == world["member"].id and e.organization_id == world["org"].id for e in usage
    )
    assert all(e.cost_usd == Decimal("0") for e in usage)


async def test_a_follow_up_is_condensed_before_searching(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    cid = await conversation(api, world)
    llm(world).queue(cite("payroll.pdf"))
    await ask(api, world, cid, QUESTION)
    rewrite = "How many days of paid vacation do full-time employees receive?"
    llm(world).queue(rewrite, cite("vacation.pdf", "Twenty-five days"))

    response = await ask(api, world, cid, "And what about holidays?")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["user_message"]["standalone_query"] == rewrite
    assert body["assistant_message"]["citations"][0]["document_filename"] == "vacation.pdf"
    condense_call, answer_call = llm(world).calls[1:]
    assert "Salaries are paid on the last working day" in condense_call.messages[1].content
    assert answer_call.messages[1].content.endswith(f"Question: {rewrite}")
    [stored_conversation] = await rows(
        session_factory, Conversation, Conversation.id == uuid.UUID(cid)
    )
    assert stored_conversation.title == QUESTION  # still the first question
    assistant_id = uuid.UUID(body["assistant_message"]["id"])
    kinds = sorted(
        e.event_type
        for e in await rows(session_factory, UsageEvent, UsageEvent.message_id == assistant_id)
    )
    assert kinds == [
        UsageEventType.LLM_COMPLETION,
        UsageEventType.QUERY_EMBEDDING,
        UsageEventType.QUERY_REWRITE,
    ]


async def test_a_given_title_is_kept(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    cid = await conversation(api, world, title="Payroll questions")
    llm(world).queue(cite("payroll.pdf"))
    await ask(api, world, cid, QUESTION)
    [stored] = await rows(session_factory, Conversation, Conversation.id == uuid.UUID(cid))
    assert stored.title == "Payroll questions"


# --- other outcomes -------------------------------------------------------------------------


async def test_an_empty_knowledge_base_gives_not_found_without_a_model_call(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    empty = await create_kb(session_factory, world["org"], name="Empty")
    cid = await conversation(api, world, knowledge_base_id=str(empty.id))

    body = (await ask(api, world, cid, QUESTION)).json()

    assistant = body["assistant_message"]
    assert (assistant["content"], assistant["answer_status"], assistant["citations"]) == (
        NOT_FOUND_ANSWER,
        "NOT_FOUND",
        [],
    )
    assert (assistant["model"], assistant["no_valid_citations"]) == (None, False)
    assert llm(world).calls == []
    usage = await rows(
        session_factory, UsageEvent, UsageEvent.message_id == uuid.UUID(assistant["id"])
    )
    assert [e.event_type for e in usage] == [UsageEventType.QUERY_EMBEDDING]


@pytest.mark.parametrize(
    ("reply", "outcome", "flagged", "content"),
    [
        (NOT_FOUND_ANSWER, "NOT_FOUND", False, NOT_FOUND_ANSWER),
        ("Probably every Friday.", "ANSWERED", True, "Probably every Friday."),
        ("Monthly [S9].", "ANSWERED", True, "Monthly."),
    ],
    ids=["model-not-found", "uncited", "fabricated-citation"],
)
async def test_answer_outcomes_are_stored(
    api: Api, world: dict[str, Any], reply: str, outcome: str, flagged: bool, content: str
) -> None:
    cid = await conversation(api, world)
    llm(world).queue(reply)
    assistant = (await ask(api, world, cid, QUESTION)).json()["assistant_message"]
    assert (assistant["answer_status"], assistant["no_valid_citations"], assistant["content"]) == (
        outcome,
        flagged,
        content,
    )
    assert assistant["citations"] == []


# --- failures -------------------------------------------------------------------------------


@pytest.mark.parametrize("error", [LLMUnavailableError("down"), LLMRequestError("bad key")])
async def test_a_failed_answer_keeps_the_question_and_stores_a_failed_message(
    api: Api, world: dict[str, Any], session_factory: Factory, error: Exception
) -> None:
    cid = await conversation(api, world)
    llm(world).queue(error)

    response = await ask(api, world, cid, QUESTION)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "LLM_UNAVAILABLE"
    messages = await rows(session_factory, Message, Message.conversation_id == uuid.UUID(cid))
    user = next(m for m in messages if m.role is MessageRole.USER)
    failed = next(m for m in messages if m.role is MessageRole.ASSISTANT)
    assert (user.content, user.status, user.standalone_query) == (
        QUESTION,
        MessageStatus.COMPLETE,
        QUESTION,
    )
    assert (failed.status, failed.content, failed.answer_status) == (
        MessageStatus.FAILED,
        FAILED_ANSWER,
        None,
    )
    assert failed.retrieval_trace == {"error": type(error).__name__}
    assert await rows(session_factory, UsageEvent, UsageEvent.message_id == failed.id) == []


async def test_a_failed_rewrite_is_a_failed_answer_too(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    cid = await conversation(api, world)
    llm(world).queue(cite("payroll.pdf"))
    await ask(api, world, cid, QUESTION)
    llm(world).queue(LLMUnavailableError("down"))

    response = await ask(api, world, cid, "And for part-timers?")

    assert response.status_code == 503
    statuses = [
        m.status
        for m in sorted(
            await rows(session_factory, Message, Message.conversation_id == uuid.UUID(cid)),
            key=lambda m: m.created_at,
        )
    ]
    assert statuses == [MessageStatus.COMPLETE] * 3 + [MessageStatus.FAILED]


async def test_failed_answers_are_left_out_of_the_history(api: Api, world: dict[str, Any]) -> None:
    cid = await conversation(api, world)
    llm(world).queue(cite("payroll.pdf"))
    await ask(api, world, cid, QUESTION)
    llm(world).queue("rewritten?", LLMUnavailableError("down"))
    assert (await ask(api, world, cid, "Second?")).status_code == 503
    llm(world).queue("rewritten again?", "Fine [S1].")

    await ask(api, world, cid, "Third?")

    condense = llm(world).calls[-2]
    history = condense.messages[1].content
    assert FAILED_ANSWER not in history
    assert history.count('<turn role="assistant">') == 1  # only the first, completed answer
    assert "Second?" in history  # the question itself was kept


# --- the request ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"content": "   "}, 422, "VALIDATION_ERROR"),
        ({"content": "x" * 2001}, 422, "VALIDATION_ERROR"),
        ({"content": "ok", "options": {"rerank": True}}, 422, "RERANK_DISABLED"),
        ({"content": "ok", "options": {"top_k": 3}}, 422, "VALIDATION_ERROR"),
        ({"content": "ok", "surprise": 1}, 422, "VALIDATION_ERROR"),
    ],
)
async def test_invalid_questions_are_refused_before_anything_is_stored(
    api: Api,
    world: dict[str, Any],
    session_factory: Factory,
    body: dict[str, Any],
    status: int,
    code: str,
) -> None:
    cid = await conversation(api, world)
    response = await api(
        world["member"], "POST", f"/orgs/{world['org'].id}/conversations/{cid}/messages", json=body
    )
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert await rows(session_factory, Message, Message.conversation_id == uuid.UUID(cid)) == []
    assert llm(world).calls == []


async def test_options_reach_retrieval(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    cid = await conversation(api, world)
    llm(world).queue("Answer [S1].")
    body = (await ask(api, world, cid, QUESTION, options={"mode": "sparse", "final_k": 1})).json()
    [stored] = await rows(
        session_factory, Message, Message.id == uuid.UUID(body["assistant_message"]["id"])
    )
    assert stored.retrieval_trace is not None
    assert stored.retrieval_trace["mode"] == "sparse"
    assert len(stored.retrieval_trace["chunks"]) == 1
    assert "dense_embed" not in stored.retrieval_trace["stages_ms"]


async def test_someone_elses_conversation_cannot_be_asked_in(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    cid = await conversation(api, world, user="member")
    response = await ask(api, world, cid, QUESTION, user="owner")
    assert (response.status_code, response.json()["error"]["code"]) == (
        404,
        "CONVERSATION_NOT_FOUND",
    )
    assert await rows(session_factory, Message, Message.conversation_id == uuid.UUID(cid)) == []


async def test_neither_the_question_nor_the_answer_is_logged(
    api: Api, world: dict[str, Any]
) -> None:
    cid = await conversation(api, world)
    llm(world).queue("The merger code is BLUE-HERON [S1].")
    with structlog.testing.capture_logs() as logs:
        await ask(api, world, cid, "What is the CONFIDENTIAL Falcon merger code?")
    assert "Falcon" not in str(logs)
    assert "BLUE-HERON" not in str(logs)
    assert any(e["event"] == "ask.answered" for e in logs)


# --- the database ---------------------------------------------------------------------------


async def test_only_assistant_messages_carry_an_answer_outcome(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    cid = await conversation(api, world)
    bad = Message(
        conversation_id=uuid.UUID(cid),
        role=MessageRole.USER,
        content="hi",
        answer_status=AnswerOutcome.ANSWERED,
    )
    with pytest.raises(IntegrityError, match="answer_fields_assistant_only"):
        await add_all_and_commit(session_factory, bad)


# --- edges found by mutation testing --------------------------------------------------------


async def test_a_conversation_renamed_back_to_the_default_keeps_that_name(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    cid = await conversation(api, world)
    llm(world).queue(cite("payroll.pdf"))
    await ask(api, world, cid, QUESTION)
    path = f"/orgs/{world['org'].id}/conversations/{cid}"
    await api(world["member"], "PATCH", path, json={"title": "New conversation"})
    llm(world).queue("Rewritten?", "Answer [S1].")

    await ask(api, world, cid, "And for part-timers?")

    [stored] = await rows(session_factory, Conversation, Conversation.id == uuid.UUID(cid))
    assert stored.title == "New conversation"  # only a first question names a conversation


async def test_the_history_reaches_the_rewrite_oldest_first(
    api: Api, world: dict[str, Any]
) -> None:
    cid = await conversation(api, world)
    llm(world).queue(cite("payroll.pdf"))
    await ask(api, world, cid, QUESTION)
    llm(world).queue("Rewritten?", "Answer [S1].")

    await ask(api, world, cid, "And for part-timers?")

    history = llm(world).calls[1].messages[1].content
    assert history.index(QUESTION) < history.index("Salaries are paid on the last working day")


async def test_a_database_error_mid_answer_still_records_a_failed_answer(
    api: Api,
    world: dict[str, Any],
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The failed statement aborts the transaction; the failure is still stored after a
    rollback, and the original error is what the caller sees."""
    from sqlalchemy import text

    from app.services import ask as ask_module

    async def broken_scope(session: AsyncSession, *args: Any, **kwargs: Any) -> Any:
        await session.execute(text("SELECT 1 / 0"))

    monkeypatch.setattr(ask_module, "resolve_search_scope", broken_scope)
    cid = await conversation(api, world)

    response = await ask(api, world, cid, QUESTION)

    assert response.status_code == 500
    messages = await rows(session_factory, Message, Message.conversation_id == uuid.UUID(cid))
    failed = [m for m in messages if m.role is MessageRole.ASSISTANT]
    assert [m.status for m in failed] == [MessageStatus.FAILED]
    assert failed[0].retrieval_trace == {"error": "DataError"}


async def test_a_rewrite_that_ran_before_a_failed_answer_is_still_counted(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    cid = await conversation(api, world)
    llm(world).queue(cite("payroll.pdf"))
    await ask(api, world, cid, QUESTION)
    llm(world).queue("Rewritten?", LLMUnavailableError("down"))

    assert (await ask(api, world, cid, "And for part-timers?")).status_code == 503

    messages = await rows(session_factory, Message, Message.conversation_id == uuid.UUID(cid))
    failed = next(m for m in messages if m.status is MessageStatus.FAILED)
    usage = await rows(session_factory, UsageEvent, UsageEvent.message_id == failed.id)
    assert [e.event_type for e in usage] == [UsageEventType.QUERY_REWRITE]
    user = max((m for m in messages if m.role is MessageRole.USER), key=lambda m: m.created_at)
    assert user.standalone_query == "Rewritten?"
