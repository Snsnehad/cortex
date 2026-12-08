"""/api/v1/orgs/{org_id}/analytics (TASK-13.01, ADR-053): owners and admins only.

``from`` and ``to`` are UTC dates, both inclusive; by default the last 30 days up to today,
at most 366 days. ``from`` after ``to``, or a longer range → 422 ``INVALID_RANGE``.
"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.dependencies.database import DbSession
from app.dependencies.orgs import AdminContext
from app.repositories.analytics import Granularity
from app.schemas.analytics import DocumentsReportOut, RetrievalReportOut, UsageReportOut
from app.services.analytics import AnalyticsService, DateRange, resolve_range

router = APIRouter(prefix="/orgs/{org_id}/analytics", tags=["analytics"])


def get_analytics_service(session: DbSession) -> AnalyticsService:
    return AnalyticsService(session)


Analytics = Annotated[AnalyticsService, Depends(get_analytics_service)]


def date_range(
    first: Annotated[
        date | None, Query(alias="from", description="First day (UTC), inclusive.")
    ] = None,
    last: Annotated[
        date | None, Query(alias="to", description="Last day (UTC), inclusive. Default: today.")
    ] = None,
) -> DateRange:
    return resolve_range(first, last, today=AnalyticsService.today())


Range = Annotated[DateRange, Depends(date_range)]


@router.get("/usage", response_model=UsageReportOut)
async def usage(
    ctx: AdminContext,
    period: Range,
    service: Analytics,
    granularity: Granularity = "day",
) -> UsageReportOut:
    """Tokens and estimated cost per period, event type and model."""
    return UsageReportOut.from_domain(await service.usage(ctx, period, granularity))


@router.get("/documents", response_model=DocumentsReportOut)
async def documents(ctx: AdminContext, period: Range, service: Analytics) -> DocumentsReportOut:
    """Documents by status, processing time p50/p95, failures by code, pages and chunks."""
    return DocumentsReportOut.from_domain(await service.documents(ctx, period))


@router.get("/retrieval", response_model=RetrievalReportOut)
async def retrieval(ctx: AdminContext, period: Range, service: Analytics) -> RetrievalReportOut:
    """Answer latency per stage (p50/p95/p99), questions per day and the "not found" rate."""
    return RetrievalReportOut.from_domain(await service.retrieval(ctx, period))
