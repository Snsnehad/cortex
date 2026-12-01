"""/api/v1/orgs/{org_id}/search (TASK-08.05; the configurable pipeline since TASK-09.03, the
trace and metrics since TASK-09.04): retrieval as an endpoint, for ADMINs.

scope (ADR-031) → the retrieval pipeline (dense and/or keyword retrieval, RRF fusion,
hydration from PostgreSQL, optional reranking, min_score, final_k), configured by the
server's settings and the request's overrides, returning the ranked chunks with how each
got there and the trace: the time each stage took and what it kept.

The question is never logged: it can contain personal or confidential data.
"""

from fastapi import APIRouter, Request

from app.core.logging import get_logger
from app.dependencies.database import DbSession
from app.dependencies.orgs import AdminContext
from app.dependencies.rate_limit import RateLimitsDep
from app.dependencies.settings import SettingsDep
from app.rag.retrieval.pipeline import RetrievalConfig, RetrievalPipeline
from app.rag.retrieval.scope import resolve_search_scope
from app.rag.retrieval.trace import RetrievalTrace
from app.schemas.search import (
    SearchConfigOut,
    SearchHitOut,
    SearchRequest,
    SearchResponse,
    TraceOut,
)

router = APIRouter(prefix="/orgs/{org_id}/search", tags=["search"])
logger = get_logger("cortex.search")


@router.post("", response_model=SearchResponse)
async def search(
    body: SearchRequest,
    ctx: AdminContext,
    session: DbSession,
    request: Request,
    rate_limits: RateLimitsDep,
    settings: SettingsDep,
) -> SearchResponse:
    await rate_limits.check(rate_limits.search_user, str(ctx.user_id), fail_closed=False)
    config = RetrievalConfig.from_settings(settings.rag).with_overrides(**body.overrides())
    state = request.app.state
    trace = RetrievalTrace()
    try:
        with trace.stage("scope"):
            scope = await resolve_search_scope(
                session, ctx, state.profiles, body.knowledge_base_ids
            )
    except BaseException:
        # A refused scope (404, 409) is a failed retrieval too; the pipeline never ran.
        trace.finish(mode=config.mode, rerank=config.rerank, outcome="error")
        raise

    result = await RetrievalPipeline(
        embedder=state.embedder,
        sparse_encoder=state.sparse_encoder,
        index=state.vector_index,
        reranker=state.reranker,
        session=session,
    ).run(scope, body.query, config, trace)

    logger.info(
        "search.done",
        mode=config.mode,
        rerank=config.rerank,
        knowledge_bases=len(scope.knowledge_base_ids),
        stages_ms=trace.stages_ms,
        counts=trace.counts,
        total_ms=trace.total_ms,
    )
    return SearchResponse(
        embedding_profile=scope.profile.name,
        knowledge_base_ids=list(scope.knowledge_base_ids),
        needs_reindex=list(scope.needs_reindex),
        config=SearchConfigOut.from_domain(config),
        hits=[SearchHitOut.from_domain(c, result.provenance[c.chunk_id]) for c in result.chunks],
        trace=TraceOut.from_domain(trace),
    )
