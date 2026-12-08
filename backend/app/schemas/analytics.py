"""Responses of /api/v1/orgs/{org_id}/analytics (TASK-13.01, ADR-053)."""

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.models import DocumentStatus, UsageEventType
from app.repositories.analytics import Granularity
from app.services.analytics import (
    DateRange,
    DocumentsReport,
    Percentiles,
    RetrievalReport,
    UsageReport,
)


class RangeOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: date = Field(alias="from", description="First day (UTC), inclusive.")
    to: date = Field(description="Last day (UTC), inclusive.")

    @classmethod
    def from_domain(cls, period: DateRange) -> "RangeOut":
        return cls(from_=period.first, to=period.last)


class PercentilesOut(BaseModel):
    """Milliseconds, rounded; null when ``count`` is 0."""

    count: int
    p50: int | None
    p95: int | None

    @classmethod
    def from_domain(cls, value: Percentiles) -> "PercentilesOut":
        return cls(count=value.count, p50=value.p50, p95=value.p95)


class LatencyOut(PercentilesOut):
    p99: int | None

    @classmethod
    def from_domain(cls, value: Percentiles) -> "LatencyOut":
        return cls(count=value.count, p50=value.p50, p95=value.p95, p99=value.p99)


class UsageTotalsOut(BaseModel):
    events: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal = Field(description="Estimated, USD (ADR-041).")


class UsagePointOut(UsageTotalsOut):
    period: date = Field(description="First day of the period (UTC; weeks start on Monday).")
    event_type: UsageEventType
    model: str


class UsageReportOut(BaseModel):
    range: RangeOut
    granularity: Granularity
    totals: UsageTotalsOut
    series: list[UsagePointOut] = Field(
        description="Periods with no usage are left out; ordered by period, type, model."
    )

    @classmethod
    def from_domain(cls, report: UsageReport) -> "UsageReportOut":
        totals = report.totals
        return cls(
            range=RangeOut.from_domain(report.range),
            granularity=report.granularity,
            totals=UsageTotalsOut(
                events=totals.events,
                input_tokens=totals.input_tokens,
                output_tokens=totals.output_tokens,
                cost_usd=totals.cost_usd,
            ),
            series=[
                UsagePointOut(
                    period=row.period,
                    event_type=UsageEventType(row.event_type),
                    model=row.model,
                    events=row.events,
                    input_tokens=row.input_tokens,
                    output_tokens=row.output_tokens,
                    cost_usd=row.cost_usd,
                )
                for row in report.series
            ],
        )


class ProcessedOut(BaseModel):
    documents: int
    pages: int
    chunks: int


class FailureOut(BaseModel):
    error_code: str
    count: int


class DocumentsReportOut(BaseModel):
    range: RangeOut
    by_status: dict[DocumentStatus, int] = Field(
        description="Now, whatever the range (documents being deleted are left out)."
    )
    uploaded: int = Field(description="Documents uploaded in the range.")
    processed: ProcessedOut = Field(description="Documents that became ready in the range.")
    processing_ms: PercentilesOut = Field(
        description="Successful processing runs finished in the range: the run itself."
    )
    end_to_end_ms: PercentilesOut = Field(
        description="The same runs from being requested to ready (queue and retries included)."
    )
    failures: list[FailureOut] = Field(
        description="Processing runs that failed for good in the range, by error code."
    )

    @classmethod
    def from_domain(cls, report: DocumentsReport) -> "DocumentsReportOut":
        return cls(
            range=RangeOut.from_domain(report.range),
            by_status=report.by_status,
            uploaded=report.uploaded,
            processed=ProcessedOut(
                documents=report.processed, pages=report.pages, chunks=report.chunks
            ),
            processing_ms=PercentilesOut.from_domain(report.processing_ms),
            end_to_end_ms=PercentilesOut.from_domain(report.end_to_end_ms),
            failures=[FailureOut(error_code=code, count=count) for code, count in report.failures],
        )


class StageLatencyOut(BaseModel):
    retrieval: LatencyOut
    rerank: LatencyOut
    generation: LatencyOut
    total: LatencyOut


class QuestionsDayOut(BaseModel):
    day: date
    questions: int = Field(description="Answers given that day, failed ones included.")
    failed: int


class OutcomesOut(BaseModel):
    answered: int
    not_found: int
    withheld: int
    failed: int


class RetrievalReportOut(BaseModel):
    range: RangeOut
    latency_ms: StageLatencyOut = Field(description="Completed answers in the range.")
    questions_per_day: list[QuestionsDayOut] = Field(
        description="Days with no questions are left out."
    )
    outcomes: OutcomesOut
    not_found_rate: float | None = Field(
        description="not_found / (answered + not_found + withheld); null without answers."
    )

    @classmethod
    def from_domain(cls, report: RetrievalReport) -> "RetrievalReportOut":
        latency = {name: LatencyOut.from_domain(value) for name, value in report.latency_ms.items()}
        outcomes = report.outcomes
        return cls(
            range=RangeOut.from_domain(report.range),
            latency_ms=StageLatencyOut(**latency),
            questions_per_day=[
                QuestionsDayOut(day=day, questions=total, failed=failed)
                for day, total, failed in report.per_day
            ],
            outcomes=OutcomesOut(
                answered=outcomes["ANSWERED"],
                not_found=outcomes["NOT_FOUND"],
                withheld=outcomes["WITHHELD"],
                failed=outcomes["FAILED"],
            ),
            not_found_rate=report.not_found_rate,
        )
