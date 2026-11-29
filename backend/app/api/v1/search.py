"""/api/v1/orgs/{org_id}/search (TASK-08.05): retrieval as an endpoint, for ADMINs.

scope (ADR-031) → dense and/or sparse retrieval → hydration from PostgreSQL (the last
authorization check) → chunks with scores and the time each stage took. Combining the two
lists (hybrid fusion) and reranking come in Phase 9; answers in Phase 10.

The question is never logged: it can contain personal or confidential data.
"""

import time

from fastapi import APIRouter, Request

from app.core.logging import get_logger
from app.dependencies.database import DbSession
from app.dependencies.orgs import AdminContext
from app.dependencies.rate_limit import RateLimitsDep
from app.rag.retrieval.dense import DenseRetriever
from app.rag.retrieval.hydrate import hydrate
from app.rag.retrieval.scope import resolve_search_scope
from app.rag.retrieval.sparse import SparseRetriever
from app.schemas.search import SearchRequest, SearchResponse, SearchResultsOut

router = APIRouter(prefix="/orgs/{org_id}/search", tags=["search"])
logger = get_logger("cortex.search")


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)


@router.post("", response_model=SearchResponse)
async def search(
    body: SearchRequest,
    ctx: AdminContext,
    session: DbSession,
    request: Request,
    rate_limits: RateLimitsDep,
) -> SearchResponse:
    await rate_limits.check(rate_limits.search_user, str(ctx.user_id), fail_closed=False)
    state = request.app.state
    timings: dict[str, float] = {}
    started_all = started = time.perf_counter()
    scope = await resolve_search_scope(session, ctx, state.profiles, body.knowledge_base_ids)
    timings["scope"] = _ms(started)

    dense = sparse = None
    hydrate_ms = 0.0
    if body.mode in ("dense", "both"):
        result = await DenseRetriever(state.embedder, state.vector_index).retrieve(
            scope, body.query, top_k=body.top_k
        )
        timings["dense_embed"] = round(result.embed_ms, 1)
        timings["dense_search"] = round(result.search_ms, 1)
        started = time.perf_counter()
        dense = SearchResultsOut.from_domain(await hydrate(session, scope, result.hits))
        hydrate_ms += _ms(started)
    if body.mode in ("sparse", "both"):
        keyword = await SparseRetriever(state.sparse_encoder, state.vector_index, session).retrieve(
            scope, body.query, top_k=body.top_k
        )
        timings["sparse_encode"] = round(keyword.encode_ms, 1)
        timings["sparse_weigh"] = round(keyword.weigh_ms, 1)
        timings["sparse_search"] = round(keyword.search_ms, 1)
        started = time.perf_counter()
        sparse = SearchResultsOut.from_domain(await hydrate(session, scope, keyword.hits))
        hydrate_ms += _ms(started)
    timings["hydrate"] = round(hydrate_ms, 1)
    timings["total"] = _ms(started_all)

    logger.info(
        "search.done",
        mode=body.mode,
        knowledge_bases=len(scope.knowledge_base_ids),
        dense_hits=len(dense.hits) if dense else None,
        sparse_hits=len(sparse.hits) if sparse else None,
        dropped=(dense.dropped if dense else 0) + (sparse.dropped if sparse else 0),
        total_ms=timings["total"],
    )
    return SearchResponse(
        mode=body.mode,
        embedding_profile=scope.profile.name,
        knowledge_base_ids=list(scope.knowledge_base_ids),
        needs_reindex=list(scope.needs_reindex),
        dense=dense,
        sparse=sparse,
        timings_ms=timings,
    )
