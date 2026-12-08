"""Organization analytics: usage and cost, documents, retrieval (TASK-13.01, ADR-053).

Ranges are whole UTC days, ``first`` and ``last`` inclusive: by default the last 30 days
up to today, at most 366 days. Owners and admins only (the route's ``AdminContext``).
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ValidationFailedError
from app.core.tenancy import OrgContext
from app.models import DocumentStatus
from app.repositories.analytics import (
    AnalyticsRepository,
    Granularity,
    RawPercentiles,
    UsageRow,
)

DEFAULT_DAYS = 30
MAX_DAYS = 366


class InvalidRangeError(ValidationFailedError):
    default_code = "INVALID_RANGE"
    default_message = "The date range is invalid."


@dataclass(frozen=True, slots=True)
class DateRange:
    first: date
    last: date

    @property
    def start(self) -> datetime:
        return datetime.combine(self.first, time.min, tzinfo=UTC)

    @property
    def end(self) -> datetime:
        """Exclusive: midnight UTC after the last day."""
        return datetime.combine(self.last + timedelta(days=1), time.min, tzinfo=UTC)


def _range_error(param: str, message: str) -> InvalidRangeError:
    return InvalidRangeError(
        message,
        details={"fields": [{"loc": ["query", param], "msg": message, "type": "value_error"}]},
    )


def resolve_range(first: date | None, last: date | None, *, today: date) -> DateRange:
    """``last`` defaults to today (UTC) and ``first`` to 29 days before ``last``."""
    last = last or today
    first = first or last - timedelta(days=DEFAULT_DAYS - 1)
    if first > last:
        raise _range_error("from", "'from' must not be after 'to'.")
    days = (last - first).days + 1
    if days > MAX_DAYS:
        raise _range_error("to", f"The range covers {days} days; at most {MAX_DAYS} are allowed.")
    return DateRange(first, last)


def _whole_ms(value: float | None) -> int | None:
    return None if value is None else round(value)


@dataclass(frozen=True, slots=True)
class Percentiles:
    count: int
    p50: int | None
    p95: int | None
    p99: int | None

    @classmethod
    def from_raw(cls, raw: RawPercentiles) -> "Percentiles":
        return cls(raw.count, _whole_ms(raw.p50), _whole_ms(raw.p95), _whole_ms(raw.p99))


@dataclass(frozen=True, slots=True)
class UsageTotals:
    events: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal


@dataclass(frozen=True, slots=True)
class UsageReport:
    range: DateRange
    granularity: Granularity
    totals: UsageTotals
    series: list[UsageRow]


@dataclass(frozen=True, slots=True)
class DocumentsReport:
    range: DateRange
    by_status: dict[DocumentStatus, int]
    uploaded: int
    processed: int
    pages: int
    chunks: int
    processing_ms: Percentiles
    end_to_end_ms: Percentiles
    failures: list[tuple[str, int]]


@dataclass(frozen=True, slots=True)
class RetrievalReport:
    range: DateRange
    latency_ms: dict[str, Percentiles]
    per_day: list[tuple[date, int, int]]
    outcomes: dict[str, int]
    not_found_rate: float | None


class AnalyticsService:
    def __init__(self, session: AsyncSession) -> None:
        self._repo = AnalyticsRepository(session)

    @staticmethod
    def today() -> date:
        return datetime.now(UTC).date()

    async def usage(
        self, ctx: OrgContext, period: DateRange, granularity: Granularity
    ) -> UsageReport:
        rows = await self._repo.usage(ctx.organization_id, period.start, period.end, granularity)
        totals = UsageTotals(
            events=sum(row.events for row in rows),
            input_tokens=sum(row.input_tokens for row in rows),
            output_tokens=sum(row.output_tokens for row in rows),
            cost_usd=sum((row.cost_usd for row in rows), Decimal("0.000000")),
        )
        return UsageReport(period, granularity, totals, rows)

    async def documents(self, ctx: OrgContext, period: DateRange) -> DocumentsReport:
        figures = await self._repo.documents(ctx.organization_id, period.start, period.end)
        return DocumentsReport(
            range=period,
            by_status=figures.by_status,
            uploaded=figures.uploaded,
            processed=figures.processed,
            pages=figures.pages,
            chunks=figures.chunks,
            processing_ms=Percentiles.from_raw(figures.processing),
            end_to_end_ms=Percentiles.from_raw(figures.end_to_end),
            failures=figures.failures,
        )

    async def retrieval(self, ctx: OrgContext, period: DateRange) -> RetrievalReport:
        figures = await self._repo.retrieval(ctx.organization_id, period.start, period.end)
        outcomes = figures.outcomes
        completed = outcomes["ANSWERED"] + outcomes["NOT_FOUND"] + outcomes["WITHHELD"]
        rate = outcomes["NOT_FOUND"] / completed if completed else None
        return RetrievalReport(
            range=period,
            latency_ms={name: Percentiles.from_raw(raw) for name, raw in figures.latency.items()},
            per_day=figures.per_day,
            outcomes=outcomes,
            not_found_rate=rate,
        )


__all__ = [
    "AnalyticsService",
    "DateRange",
    "InvalidRangeError",
    "resolve_range",
]
