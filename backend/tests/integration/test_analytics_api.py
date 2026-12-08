"""Organization analytics (TASK-13.01, ADR-053): usage and cost, documents, retrieval.

Seeded rows with known timestamps check the sums, the UTC day boundaries (``from`` and
``to`` inclusive), the percentiles (``percentile_cont``: linear interpolation) and that
another organization's rows never count. Owners and admins only.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import (
    AnswerOutcome,
    Conversation,
    Document,
    DocumentStatus,
    JobStatus,
    JobType,
    Message,
    MessageRole,
    MessageStatus,
    Organization,
    ProcessingJob,
    UsageEvent,
    UsageEventType,
)
from app.repositories.analytics import AnalyticsRepository
from app.services.analytics import AnalyticsService, resolve_range
from tests.integration.api_helpers import Api, code, team
from tests.integration.db_helpers import add_all_and_commit, new_document
from tests.integration.factories import create_kb, create_org, create_user

pytestmark = pytest.mark.anyio

Factory = async_sessionmaker[AsyncSession]
ROUTES = ("usage", "documents", "retrieval")
DEC_1 = date(2026, 12, 1)


def at(day: int, hour: int = 12, minute: int = 0, second: int = 0) -> datetime:
    """A UTC time in December 2026."""
    return datetime(2026, 12, day, hour, minute, second, tzinfo=UTC)


@pytest.fixture
async def world(session_factory: Factory) -> dict[str, Any]:
    t = await team(session_factory)
    t["kb"] = await create_kb(session_factory, t["org"], name="Handbook")
    other_owner = await create_user(session_factory)
    t["other"] = await create_org(session_factory, owner=other_owner, name="Other")
    t["other_owner"] = other_owner
    t["other_kb"] = await create_kb(session_factory, t["other"], name="Other handbook")
    return t


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch: pytest.MonkeyPatch) -> date:
    today = date(2026, 12, 20)
    monkeypatch.setattr(AnalyticsService, "today", staticmethod(lambda: today))
    return today


async def report(
    api: Api, world: dict[str, Any], route: str, user: str = "admin", **params: Any
) -> Any:
    query = urlencode({k: v for k, v in params.items() if v is not None})
    path = f"/orgs/{world['org'].id}/analytics/{route}"
    return await api(world[user], "GET", f"{path}?{query}" if query else path)


async def ok(api: Api, world: dict[str, Any], route: str, **params: Any) -> Any:
    response = await report(api, world, route, **params)
    assert response.status_code == 200, response.text
    return response.json()


# --- who may read, and the date range ------------------------------------------------


@pytest.mark.parametrize("route", ROUTES)
async def test_owners_and_admins_only(api: Api, world: dict[str, Any], route: str) -> None:
    for user in ("owner", "admin"):
        assert (await report(api, world, route, user)).status_code == 200
    assert code(await report(api, world, route, "member")) == (403, "PERMISSION_DENIED")
    assert code(await report(api, world, route, "outsider")) == (404, "ORGANIZATION_NOT_FOUND")
    anonymous = await api(None, "GET", f"/orgs/{world['org'].id}/analytics/{route}")
    assert code(anonymous) == (401, "UNAUTHENTICATED")


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({}, {"from": "2026-11-21", "to": "2026-12-20"}),  # 30 days up to today (UTC)
        ({"from": "2026-12-01"}, {"from": "2026-12-01", "to": "2026-12-20"}),
        ({"to": "2026-12-10"}, {"from": "2026-11-11", "to": "2026-12-10"}),
        ({"from": "2026-12-05", "to": "2026-12-05"}, {"from": "2026-12-05", "to": "2026-12-05"}),
        ({"from": "2025-12-20", "to": "2026-12-20"}, {"from": "2025-12-20", "to": "2026-12-20"}),
    ],
)
async def test_the_range_defaults_to_the_last_30_days(
    api: Api, world: dict[str, Any], params: dict[str, str], expected: dict[str, str]
) -> None:
    for route in ROUTES:
        assert (await ok(api, world, route, **params))["range"] == expected


@pytest.mark.parametrize(
    ("params", "field", "message"),
    [
        ({"from": "2026-12-06", "to": "2026-12-05"}, "from", "'from' must not be after 'to'."),
        ({"from": "2026-12-21"}, "from", "'from' must not be after 'to'."),
        (
            {"from": "2025-12-19", "to": "2026-12-20"},
            "to",
            "The range covers 367 days; at most 366 are allowed.",
        ),
    ],
)
async def test_an_invalid_range_is_refused(
    api: Api, world: dict[str, Any], params: dict[str, str], field: str, message: str
) -> None:
    for route in ROUTES:
        response = await report(api, world, route, **params)
        assert code(response) == (422, "INVALID_RANGE")
        assert response.json()["error"]["details"]["fields"] == [
            {"loc": ["query", field], "msg": message, "type": "value_error"}
        ]


async def test_malformed_parameters_are_refused(api: Api, world: dict[str, Any]) -> None:
    assert code(await report(api, world, "usage", **{"from": "yesterday"}))[0] == 422
    assert code(await report(api, world, "usage", granularity="hour"))[0] == 422


# --- usage and cost ------------------------------------------------------------------


def usage_event(
    org: Organization,
    when: datetime,
    event_type: UsageEventType = UsageEventType.LLM_COMPLETION,
    model: str = "gpt-x",
    tokens: tuple[int, int] = (100, 10),
    cost: str = "0.001000",
) -> UsageEvent:
    return UsageEvent(
        id=uuid.uuid4(),
        organization_id=org.id,
        event_type=event_type,
        provider="openai",
        model=model,
        input_tokens=tokens[0],
        output_tokens=tokens[1],
        cost_usd=Decimal(cost),
        created_at=when,
    )


async def test_usage_by_day_type_and_model(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    org = world["org"]
    await add_all_and_commit(
        session_factory,
        # Before the range (the last microsecond of 30 Nov) and after it (midnight 4 Dec).
        usage_event(org, datetime(2026, 11, 30, 23, 59, 59, 999999, tzinfo=UTC)),
        usage_event(org, at(4, 0)),
        # 1 Dec, from its first instant: two answers and a rewrite.
        usage_event(org, at(1, 0), cost="0.000001"),
        usage_event(org, at(1, 9), tokens=(200, 20), cost="0.002500"),
        usage_event(org, at(1, 10), UsageEventType.QUERY_REWRITE, tokens=(50, 5), cost="0.0001"),
        # 3 Dec to its last second: an embedding with a local model, free.
        usage_event(
            org, at(3, 23, 59, 59), UsageEventType.DOC_EMBEDDING, "bge-small", (900, 0), "0"
        ),
        usage_event(org, at(3, 8), model="gpt-y", cost="0.010000"),
        # Another organization, same day.
        usage_event(world["other"], at(1, 9), cost="5"),
    )
    body = await ok(api, world, "usage", **{"from": "2026-12-01", "to": "2026-12-03"})
    assert body["granularity"] == "day"
    assert body["series"] == [
        {
            "period": "2026-12-01",
            "event_type": "LLM_COMPLETION",
            "model": "gpt-x",
            "events": 2,
            "input_tokens": 300,
            "output_tokens": 30,
            "cost_usd": "0.002501",
        },
        {
            "period": "2026-12-01",
            "event_type": "QUERY_REWRITE",
            "model": "gpt-x",
            "events": 1,
            "input_tokens": 50,
            "output_tokens": 5,
            "cost_usd": "0.000100",
        },
        {
            "period": "2026-12-03",
            "event_type": "DOC_EMBEDDING",
            "model": "bge-small",
            "events": 1,
            "input_tokens": 900,
            "output_tokens": 0,
            "cost_usd": "0.000000",
        },
        {
            "period": "2026-12-03",
            "event_type": "LLM_COMPLETION",
            "model": "gpt-y",
            "events": 1,
            "input_tokens": 100,
            "output_tokens": 10,
            "cost_usd": "0.010000",
        },
    ]
    assert body["totals"] == {
        "events": 5,
        "input_tokens": 1350,
        "output_tokens": 45,
        "cost_usd": "0.012601",
    }


async def test_usage_by_week_and_month(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    org = world["org"]
    await add_all_and_commit(
        session_factory,
        usage_event(org, datetime(2026, 11, 29, 12, tzinfo=UTC)),  # Sunday
        usage_event(org, datetime(2026, 11, 30, 12, tzinfo=UTC)),  # Monday
        usage_event(org, at(6, 23)),  # Sunday
        usage_event(org, at(7, 1)),  # Monday
    )
    params = {"from": "2026-11-29", "to": "2026-12-07"}
    weeks = await ok(api, world, "usage", granularity="week", **params)
    assert [(p["period"], p["events"]) for p in weeks["series"]] == [
        ("2026-11-23", 1),
        ("2026-11-30", 2),
        ("2026-12-07", 1),
    ]
    months = await ok(api, world, "usage", granularity="month", **params)
    assert [(p["period"], p["events"]) for p in months["series"]] == [
        ("2026-11-01", 2),
        ("2026-12-01", 2),
    ]


async def test_usage_without_events(api: Api, world: dict[str, Any]) -> None:
    body = await ok(api, world, "usage")
    assert body["series"] == []
    assert body["totals"] == {
        "events": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cost_usd": "0.000000",
    }


# --- documents -----------------------------------------------------------------------


def document(kb: Any, status: DocumentStatus, created: datetime, **fields: Any) -> Document:
    doc = new_document(kb, content=f"doc-{uuid.uuid4()}", status=status)
    doc.created_at = created
    for name, value in fields.items():
        setattr(doc, name, value)
    return doc


def job(
    doc: Document,
    status: JobStatus,
    *,
    created: datetime,
    started: datetime | None,
    finished: datetime | None,
    job_type: JobType = JobType.INGEST,
    error_code: str | None = None,
) -> ProcessingJob:
    return ProcessingJob(
        id=uuid.uuid4(),
        organization_id=doc.organization_id,
        document_id=doc.id,
        job_type=job_type,
        status=status,
        attempts=1,
        created_at=created,
        started_at=started,
        finished_at=finished,
        error_code=error_code,
    )


async def test_documents(api: Api, world: dict[str, Any], session_factory: Factory) -> None:
    kb, early = world["kb"], at(1, 0)
    ready = [
        document(
            kb, DocumentStatus.READY, at(2), processed_at=at(2, 13), page_count=10, chunk_count=40
        ),
        document(
            kb,
            DocumentStatus.READY,
            at(3),
            processed_at=at(3, 23, 59),
            page_count=None,
            chunk_count=5,
        ),
        # Became ready before the range: counted by status, not as processed in the range.
        document(
            kb,
            DocumentStatus.READY,
            at(1),
            processed_at=datetime(2026, 11, 30, 23, tzinfo=UTC),
            page_count=99,
            chunk_count=99,
        ),
    ]
    # Processed once in the range, then failed when processed again: not counted as processed.
    failed = document(
        kb, DocumentStatus.FAILED, at(2), processed_at=at(2, 1), page_count=5, chunk_count=5
    )
    pending = document(kb, DocumentStatus.PENDING, datetime(2026, 11, 1, tzinfo=UTC))
    deleting = document(kb, DocumentStatus.DELETING, at(2))
    foreign = document(
        world["other_kb"], DocumentStatus.READY, at(2), processed_at=at(2), chunk_count=7
    )
    await add_all_and_commit(session_factory, *ready, failed, pending, deleting, foreign)

    def run(doc: Document, seconds: float, queued: float, finished: datetime) -> ProcessingJob:
        return job(
            doc,
            JobStatus.SUCCEEDED,
            created=finished - timedelta(seconds=queued),
            started=finished - timedelta(seconds=seconds),
            finished=finished,
        )

    await add_all_and_commit(
        session_factory,
        # Successful runs in the range: 1, 2, 3 and 4 s of work; 2, 4, 6 and 4 s overall.
        run(ready[0], 1, 2, at(2, 13)),
        run(ready[1], 2, 4, at(3, 23, 59)),
        run(ready[0], 3, 6, at(3, 9)),  # reprocessed
        job(
            ready[1],
            JobStatus.SUCCEEDED,
            created=at(3, 9),
            started=at(3, 9),
            finished=at(3, 9, 0, 4),
            job_type=JobType.REINDEX,
        ),
        # Not counted: finished before or just after the range (midnight), a deletion, a
        # cancelled run, still running.
        run(ready[2], 50, 50, datetime(2026, 11, 30, 23, tzinfo=UTC)),
        run(ready[2], 60, 60, at(4, 0)),
        job(ready[2], JobStatus.CANCELLED, created=at(2), started=at(2), finished=at(2, 0, 9)),
        job(
            ready[0],
            JobStatus.SUCCEEDED,
            created=at(2),
            started=at(2),
            finished=at(2, 13),
            job_type=JobType.DELETE,
        ),
        job(pending, JobStatus.RUNNING, created=at(2), started=at(2), finished=None),
        # Failed for good in the range: two text-too-long, one timeout, one unknown (the most
        # frequent first, then by code); a retry is not final.
        job(
            failed,
            JobStatus.FAILED,
            created=early,
            started=at(2),
            finished=at(2),
            error_code="TEXT_TOO_LONG",
        ),
        job(
            failed,
            JobStatus.FAILED,
            created=early,
            started=at(3),
            finished=at(3),
            error_code="TEXT_TOO_LONG",
        ),
        job(failed, JobStatus.FAILED, created=early, started=at(3), finished=at(3)),
        job(
            failed,
            JobStatus.FAILED,
            created=early,
            started=at(1),
            finished=at(1),
            error_code="EXTRACTION_TIMEOUT",
        ),
        job(
            failed,
            JobStatus.FAILED,
            created=early,
            started=at(3, 23),
            finished=at(4, 0),
            error_code="AFTER_THE_RANGE",
        ),
        job(
            failed,
            JobStatus.RETRYING,
            created=early,
            started=at(3),
            finished=None,
            error_code="EMBEDDING_UNAVAILABLE",
        ),
        job(
            foreign,
            JobStatus.FAILED,
            created=at(2),
            started=at(2),
            finished=at(2),
            error_code="OTHER_ORG",
        ),
    )
    body = await ok(api, world, "documents", **{"from": "2026-12-01", "to": "2026-12-03"})
    assert body["by_status"] == {"PENDING": 1, "PROCESSING": 0, "READY": 3, "FAILED": 1}
    assert body["uploaded"] == 4  # three ready and the failed one; not the pending (November)
    assert body["processed"] == {"documents": 2, "pages": 10, "chunks": 45}
    # percentile_cont over 1000, 2000, 3000, 4000 ms: p50 2500, p95 3850.
    assert body["processing_ms"] == {"count": 4, "p50": 2500, "p95": 3850}
    assert body["end_to_end_ms"] == {"count": 4, "p50": 4000, "p95": 5700}
    assert body["failures"] == [
        {"error_code": "TEXT_TOO_LONG", "count": 2},
        {"error_code": "EXTRACTION_TIMEOUT", "count": 1},
        {"error_code": "UNKNOWN", "count": 1},
    ]


async def test_documents_without_any(api: Api, world: dict[str, Any]) -> None:
    body = await ok(api, world, "documents")
    assert body["by_status"] == {"PENDING": 0, "PROCESSING": 0, "READY": 0, "FAILED": 0}
    assert body["uploaded"] == 0
    assert body["processed"] == {"documents": 0, "pages": 0, "chunks": 0}
    assert body["processing_ms"] == {"count": 0, "p50": None, "p95": None}
    assert body["end_to_end_ms"] == {"count": 0, "p50": None, "p95": None}
    assert body["failures"] == []


# --- retrieval -----------------------------------------------------------------------


def answer(
    conversation: Conversation,
    when: datetime,
    status: MessageStatus = MessageStatus.COMPLETE,
    outcome: AnswerOutcome | None = AnswerOutcome.ANSWERED,
    latency: tuple[int | None, int | None, int | None, int | None] = (None, None, None, None),
) -> Message:
    retrieval, rerank, generation, total = latency
    return Message(
        id=uuid.uuid4(),
        conversation_id=conversation.id,
        role=MessageRole.ASSISTANT,
        content="An answer.",
        status=status,
        answer_status=outcome if status == MessageStatus.COMPLETE else None,
        retrieval_latency_ms=retrieval,
        rerank_latency_ms=rerank,
        generation_latency_ms=generation,
        total_latency_ms=total,
        created_at=when,
    )


async def test_retrieval(api: Api, world: dict[str, Any], session_factory: Factory) -> None:
    def conversation_in(org: Organization, kb: Any) -> Conversation:
        return Conversation(
            id=uuid.uuid4(),
            organization_id=org.id,
            knowledge_base_id=kb.id,
            user_id=world["member"].id,
            title="Leave",
        )

    mine = conversation_in(world["org"], world["kb"])
    theirs = conversation_in(world["other"], world["other_kb"])
    theirs.user_id = world["other_owner"].id
    await add_all_and_commit(session_factory, mine, theirs)
    await add_all_and_commit(
        session_factory,
        # 1 Dec: three answered, one not found (latencies 100..400 ms of retrieval).
        answer(mine, at(1, 0), latency=(100, None, 1000, 1200)),
        answer(mine, at(1, 9), latency=(200, None, 2000, 2300)),
        answer(mine, at(1, 10), latency=(300, 40, 3000, 3400)),
        answer(mine, at(1, 11), outcome=AnswerOutcome.NOT_FOUND, latency=(400, None, 500, 1000)),
        # 3 Dec: one withheld, two failed (their partial latencies do not count).
        answer(mine, at(3, 23, 59), outcome=AnswerOutcome.WITHHELD, latency=(None,) * 4),
        answer(mine, at(3, 8), MessageStatus.FAILED, latency=(9000, None, None, 9000)),
        answer(mine, at(3, 9), MessageStatus.FAILED),
        # Questions are not answers; out of range; another organization.
        Message(
            id=uuid.uuid4(),
            conversation_id=mine.id,
            role=MessageRole.USER,
            content="Q?",
            status=MessageStatus.COMPLETE,
            created_at=at(1, 9),
        ),
        answer(mine, at(4, 0), latency=(5000, 5000, 5000, 5000)),
        answer(theirs, at(1, 9), outcome=AnswerOutcome.NOT_FOUND, latency=(7000,) * 4),
    )
    body = await ok(api, world, "retrieval", **{"from": "2026-12-01", "to": "2026-12-03"})
    assert body["latency_ms"] == {
        # 100, 200, 300, 400: p50 250, p95 385, p99 397.
        "retrieval": {"count": 4, "p50": 250, "p95": 385, "p99": 397},
        "rerank": {"count": 1, "p50": 40, "p95": 40, "p99": 40},
        # 500, 1000, 2000, 3000: p50 1500, p95 2850, p99 2970.
        "generation": {"count": 4, "p50": 1500, "p95": 2850, "p99": 2970},
        # 1000, 1200, 2300, 3400: p50 1750, p95 3235, p99 3367.
        "total": {"count": 4, "p50": 1750, "p95": 3235, "p99": 3367},
    }
    assert body["questions_per_day"] == [
        {"day": "2026-12-01", "questions": 4, "failed": 0},
        {"day": "2026-12-03", "questions": 3, "failed": 2},
    ]
    assert body["outcomes"] == {"answered": 3, "not_found": 1, "withheld": 1, "failed": 2}
    assert body["not_found_rate"] == pytest.approx(0.2)


async def test_retrieval_without_answers(api: Api, world: dict[str, Any]) -> None:
    body = await ok(api, world, "retrieval")
    empty = {"count": 0, "p50": None, "p95": None, "p99": None}
    assert body["latency_ms"] == dict.fromkeys(
        ("retrieval", "rerank", "generation", "total"), empty
    )
    assert body["questions_per_day"] == []
    assert body["outcomes"] == {"answered": 0, "not_found": 0, "withheld": 0, "failed": 0}
    assert body["not_found_rate"] is None


# --- days are UTC days, whatever the database session's time zone ---------------------


async def test_days_are_utc_days_in_any_session_time_zone(
    world: dict[str, Any], session_factory: Factory
) -> None:
    """20:00 UTC on 1 December is already 2 December in Tokyo: it still counts for the 1st."""
    conversation = Conversation(
        id=uuid.uuid4(),
        organization_id=world["org"].id,
        knowledge_base_id=world["kb"].id,
        user_id=world["member"].id,
        title="Leave",
    )
    await add_all_and_commit(session_factory, conversation)
    await add_all_and_commit(
        session_factory,
        usage_event(world["org"], at(1, 20)),
        answer(conversation, at(1, 20)),
    )
    period = resolve_range(DEC_1, DEC_1, today=DEC_1)
    async with session_factory() as session:
        await session.execute(text("SET TIME ZONE 'Asia/Tokyo'"))
        repo = AnalyticsRepository(session)
        usage = await repo.usage(world["org"].id, period.start, period.end, "day")
        retrieval = await repo.retrieval(world["org"].id, period.start, period.end)
    assert [(row.period, row.events) for row in usage] == [(DEC_1, 1)]
    assert retrieval.per_day == [(DEC_1, 1, 0)]
