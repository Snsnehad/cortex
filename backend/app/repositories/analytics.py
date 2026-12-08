"""Aggregate queries behind /orgs/{org_id}/analytics (TASK-13.01, ADR-053).

Every query is scoped to one organization and to ``[start, end)``, a range of whole UTC days.
Periods and days are UTC dates. Percentiles use PostgreSQL's ``percentile_cont`` (linear
interpolation, NULLs ignored) and are rounded to whole milliseconds by the caller.
"""

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Date, Float, and_, cast, extract, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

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
    ProcessingJob,
    UsageEvent,
)

Granularity = Literal["day", "week", "month"]
# Granularity is validated by the API (a Literal), and only these constants reach the SQL:
# date_trunc's unit must be written identically in SELECT and GROUP BY, so it is not a bind
# parameter (two parameters would be two different expressions to PostgreSQL).
_TRUNC_UNIT: dict[str, str] = {"day": "'day'", "week": "'week'", "month": "'month'"}

# Documents being deleted are hidden from every read (ADR-012); analytics follow suit.
DOCUMENT_STATUSES = (
    DocumentStatus.PENDING,
    DocumentStatus.PROCESSING,
    DocumentStatus.READY,
    DocumentStatus.FAILED,
)
PROCESSING_JOB_TYPES = (JobType.INGEST, JobType.REINDEX)


def utc_date(column: Any) -> ColumnElement[date]:
    """The UTC calendar date of a timestamptz column."""
    return cast(func.timezone("UTC", column), Date)


def _ms(interval: Any) -> ColumnElement[float]:
    return cast(extract("epoch", interval) * 1000, Float)


def _percentile(fraction: float, value: Any) -> ColumnElement[float]:
    return func.percentile_cont(fraction).within_group(value)


@dataclass(frozen=True, slots=True)
class UsageRow:
    period: date
    event_type: str
    model: str
    events: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal


@dataclass(frozen=True, slots=True)
class RawPercentiles:
    count: int
    p50: float | None
    p95: float | None
    p99: float | None = None


@dataclass(slots=True)
class DocumentFigures:
    by_status: dict[DocumentStatus, int] = field(
        default_factory=lambda: dict.fromkeys(DOCUMENT_STATUSES, 0)
    )
    uploaded: int = 0
    processed: int = 0
    pages: int = 0
    chunks: int = 0
    processing: RawPercentiles = RawPercentiles(0, None, None)
    end_to_end: RawPercentiles = RawPercentiles(0, None, None)
    failures: list[tuple[str, int]] = field(default_factory=list)


@dataclass(slots=True)
class RetrievalFigures:
    latency: dict[str, RawPercentiles]
    per_day: list[tuple[date, int, int]]  # day, answers, failed answers
    outcomes: dict[str, int]  # ANSWERED / NOT_FOUND / WITHHELD / FAILED


class AnalyticsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def usage(
        self,
        organization_id: uuid.UUID,
        start: datetime,
        end: datetime,
        granularity: Granularity,
    ) -> list[UsageRow]:
        unit: ColumnElement[str] = literal_column(_TRUNC_UNIT[granularity])
        period = cast(
            func.date_trunc(unit, func.timezone("UTC", UsageEvent.created_at)), Date
        ).label("period")
        rows = await self._session.execute(
            select(
                period,
                UsageEvent.event_type,
                UsageEvent.model,
                func.count(),
                func.coalesce(func.sum(UsageEvent.input_tokens), 0),
                func.coalesce(func.sum(UsageEvent.output_tokens), 0),
                func.coalesce(func.sum(UsageEvent.cost_usd), 0),
            )
            .where(
                UsageEvent.organization_id == organization_id,
                UsageEvent.created_at >= start,
                UsageEvent.created_at < end,
            )
            .group_by(period, UsageEvent.event_type, UsageEvent.model)
            .order_by(period, UsageEvent.event_type, UsageEvent.model)
        )
        return [
            UsageRow(
                period=day,
                event_type=str(event_type),
                model=model,
                events=int(events),
                input_tokens=int(tokens_in),
                output_tokens=int(tokens_out),
                cost_usd=Decimal(cost),
            )
            for day, event_type, model, events, tokens_in, tokens_out, cost in rows
        ]

    async def documents(
        self, organization_id: uuid.UUID, start: datetime, end: datetime
    ) -> DocumentFigures:
        figures = DocumentFigures()
        session = self._session
        live = and_(
            Document.organization_id == organization_id,
            Document.status.in_(DOCUMENT_STATUSES),
        )

        # Now, whatever the range: how the organization's documents stand.
        for status, count in await session.execute(
            select(Document.status, func.count()).where(live).group_by(Document.status)
        ):
            figures.by_status[status] = int(count)

        figures.uploaded = int(
            await session.scalar(
                select(func.count()).where(
                    live, Document.created_at >= start, Document.created_at < end
                )
            )
            or 0
        )

        processed = (
            await session.execute(
                select(
                    func.count(),
                    func.coalesce(func.sum(Document.page_count), 0),
                    func.coalesce(func.sum(Document.chunk_count), 0),
                ).where(
                    Document.organization_id == organization_id,
                    Document.status == DocumentStatus.READY,
                    Document.processed_at >= start,
                    Document.processed_at < end,
                )
            )
        ).one()
        figures.processed, figures.pages, figures.chunks = (int(value) for value in processed)

        # Successful processing runs that finished in the range. "processing" is the
        # successful attempt alone; "end to end" is from the request (queued) to ready,
        # including waiting in the queue and earlier failed attempts.
        working = _ms(ProcessingJob.finished_at - ProcessingJob.started_at)
        overall = _ms(ProcessingJob.finished_at - ProcessingJob.created_at)
        finished_in_range = and_(
            ProcessingJob.organization_id == organization_id,
            ProcessingJob.job_type.in_(PROCESSING_JOB_TYPES),
            ProcessingJob.finished_at >= start,
            ProcessingJob.finished_at < end,
        )
        count, p50, p95, e_p50, e_p95 = (
            await session.execute(
                select(
                    func.count(),
                    _percentile(0.5, working),
                    _percentile(0.95, working),
                    _percentile(0.5, overall),
                    _percentile(0.95, overall),
                ).where(
                    finished_in_range,
                    ProcessingJob.status == JobStatus.SUCCEEDED,
                    ProcessingJob.started_at.is_not(None),
                )
            )
        ).one()
        figures.processing = RawPercentiles(int(count), p50, p95)
        figures.end_to_end = RawPercentiles(int(count), e_p50, e_p95)

        error_code = func.coalesce(ProcessingJob.error_code, "UNKNOWN").label("error_code")
        failures = await session.execute(
            select(error_code, func.count().label("failures"))
            .where(finished_in_range, ProcessingJob.status == JobStatus.FAILED)
            .group_by(error_code)
            .order_by(func.count().desc(), error_code)
        )
        figures.failures = [(code, int(count)) for code, count in failures]
        return figures

    async def retrieval(
        self, organization_id: uuid.UUID, start: datetime, end: datetime
    ) -> RetrievalFigures:
        session = self._session
        answers = and_(
            Conversation.organization_id == organization_id,
            Message.role == MessageRole.ASSISTANT,
            Message.created_at >= start,
            Message.created_at < end,
        )
        joined = (
            select()
            .select_from(Message)
            .join(Conversation, Conversation.id == Message.conversation_id)
        )

        stages = {
            "retrieval": Message.retrieval_latency_ms,
            "rerank": Message.rerank_latency_ms,
            "generation": Message.generation_latency_ms,
            "total": Message.total_latency_ms,
        }
        columns: list[Any] = []
        for column in stages.values():
            columns += [
                func.count(column),
                _percentile(0.5, column),
                _percentile(0.95, column),
                _percentile(0.99, column),
            ]
        # Latency of completed answers only: a failed answer stops part-way.
        completed = Message.status == MessageStatus.COMPLETE
        values = (
            await session.execute(joined.add_columns(*columns).where(answers, completed))
        ).one()
        latency = {
            name: RawPercentiles(int(values[i * 4]), *values[i * 4 + 1 : i * 4 + 4])
            for i, name in enumerate(stages)
        }

        day = utc_date(Message.created_at).label("day")
        failed = func.count().filter(Message.status == MessageStatus.FAILED)
        per_day = [
            (when, int(total), int(failures))
            for when, total, failures in await session.execute(
                joined.add_columns(day, func.count(), failed)
                .where(answers)
                .group_by(day)
                .order_by(day)
            )
        ]

        outcomes = {outcome.value: 0 for outcome in AnswerOutcome} | {"FAILED": 0}
        for status, answer_status, count in await session.execute(
            joined.add_columns(Message.status, Message.answer_status, func.count())
            .where(answers)
            .group_by(Message.status, Message.answer_status)
        ):
            if status == MessageStatus.FAILED:
                outcomes["FAILED"] += int(count)
            elif answer_status is not None:
                outcomes[str(answer_status)] += int(count)
        return RetrievalFigures(latency=latency, per_day=per_day, outcomes=outcomes)
