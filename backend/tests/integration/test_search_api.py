"""POST /api/v1/orgs/{org_id}/search (TASK-08.05, TASK-09.03), end to end through the API:
real models, the real Qdrant (this test's own collections) and PostgreSQL."""

import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import Document, DocumentChunk, DocumentStatus, KnowledgeBase
from app.models.document import chunk_id
from app.rag.index.vector_index import IndexedChunk
from tests.integration.api_helpers import Api, team
from tests.integration.conftest import drop_collections
from tests.integration.db_helpers import add_all_and_commit, new_document
from tests.integration.factories import create_kb

pytestmark = pytest.mark.anyio

Factory = async_sessionmaker[AsyncSession]

PASSAGES = {
    "vacation": "Full-time employees receive twenty-five days of paid vacation per calendar year.",
    "payroll": "Salaries are paid monthly, on the last working day of each month.",
    "invoice": (
        "Invoice 1084213 from Kessler Druck for printed catalogues is on hold: missing receipt."
    ),
}


@pytest.fixture
async def world(
    session_factory: Factory, api_app: FastAPI, test_settings: Settings
) -> AsyncIterator[dict[str, Any]]:
    t = await team(session_factory)
    t["kb"] = await create_kb(session_factory, t["org"], name="Handbook")
    t["docs"] = {
        name: await index_passage(session_factory, api_app, t["kb"], name, text)
        for name, text in PASSAGES.items()
    }
    try:
        yield t
    finally:
        await drop_collections(test_settings)


async def index_passage(
    factory: Factory,
    app: FastAPI,
    kb: KnowledgeBase,
    name: str,
    text: str,
    *,
    status: DocumentStatus = DocumentStatus.READY,
) -> Document:
    """A READY document with one chunk, embedded with the API's own models and indexed."""
    profile = app.state.profiles.active
    document = new_document(kb, content=f"{name}-{uuid.uuid4()}", status=status)
    document.filename = f"{name}.pdf"
    chunk = DocumentChunk(
        id=chunk_id(document.id, profile.name, 0),
        organization_id=kb.organization_id,
        knowledge_base_id=kb.id,
        document_id=document.id,
        embedding_profile=profile.name,
        chunk_index=0,
        text=text,
        token_count=len(text.split()),
        char_start=0,
        char_end=len(text),
        page_start=1,
        page_end=1,
        section_path="Policies",
        content_hash="0" * 64,
        indexed_at=datetime.now(UTC),
    )
    [dense] = await app.state.embedder.embed_documents([text])
    [sparse] = await app.state.sparse_encoder.encode_documents([text])
    chunk.sparse_term_ids = list(sparse.indices)  # keyword weights are per scope (ADR-033)
    await add_all_and_commit(factory, document, chunk)
    await app.state.vector_index.upsert(
        profile,
        [
            IndexedChunk(
                id=chunk.id,
                organization_id=kb.organization_id,
                knowledge_base_id=kb.id,
                document_id=document.id,
                chunk_index=0,
                dense=dense,
                sparse=sparse,
                page_start=1,
                page_end=1,
            )
        ],
    )
    return document


async def search(api: Api, user: Any, org_id: Any, **body: Any) -> Any:
    return await api(user, "POST", f"/orgs/{org_id}/search", json=body)


def filenames(body: dict[str, Any]) -> list[str]:
    return [hit["document_filename"] for hit in body["hits"]]


# --- results --------------------------------------------------------------------------------


async def test_hybrid_search_returns_the_right_passage_with_everything_shown(
    api: Api, world: dict[str, Any]
) -> None:
    response = await search(api, world["admin"], world["org"].id, query="When are salaries paid?")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["config"] == {
        "mode": "hybrid",
        "top_k_dense": 40,
        "top_k_sparse": 40,
        "fused_k": 30,
        "rerank": False,
        "rerank_top_n": 10,
        "final_k": 6,
        "min_score": None,
        "dense_weight": 1.0,
        "sparse_weight": 1.0,
        "rrf_k": 60,
    }
    assert body["embedding_profile"] == "bge-small-en-v1.5__384__v2"
    assert body["knowledge_base_ids"] == [str(world["kb"].id)]
    assert body["needs_reindex"] == []
    assert filenames(body)[0] == "payroll.pdf"
    hit = body["hits"][0]
    assert hit["text"] == PASSAGES["payroll"]
    assert (hit["page_start"], hit["page_end"], hit["section_path"]) == (1, 1, "Policies")
    assert hit["document_id"] == str(world["docs"]["payroll"].id)
    assert hit["knowledge_base_id"] == str(world["kb"].id)
    # First in both lists: how it got there, and the fused score as the final one.
    assert hit["provenance"] == {
        "dense_rank": 1,
        "sparse_rank": 1,
        "fused_score": pytest.approx(2 / 61),
        "rerank_score": None,
    }
    assert hit["score"] == pytest.approx(2 / 61)
    trace = body["trace"]
    assert list(trace["stages_ms"]) == [  # in the order they ran
        "scope",
        "dense_embed",
        "dense_search",
        "sparse_encode",
        "sparse_weigh",
        "sparse_search",
        "fuse",
        "hydrate",
    ]
    assert trace["counts"] == {
        "dense_hits": 3,
        "sparse_hits": 2,  # payroll ("salaries", "paid") and vacation ("paid")
        "candidates": 3,
        "hydrated": 3,
        "dropped": 0,
        "returned": 3,
    }
    assert trace["total_ms"] >= sum(trace["stages_ms"].values()) - 1  # rounding


async def test_keywords_find_an_invoice_number(api: Api, world: dict[str, Any]) -> None:
    response = await search(api, world["admin"], world["org"].id, query="1084213", mode="sparse")

    body = response.json()
    assert filenames(body) == ["invoice.pdf"]
    assert body["hits"][0]["provenance"] == {
        "dense_rank": None,
        "sparse_rank": 1,
        "fused_score": None,
        "rerank_score": None,
    }
    assert "dense_embed" not in body["trace"]["stages_ms"]


async def test_dense_only_with_final_k(api: Api, world: dict[str, Any]) -> None:
    response = await search(
        api, world["owner"], world["org"].id, query="holidays", mode="dense", final_k=2
    )

    body = response.json()
    assert (body["config"]["mode"], body["config"]["final_k"]) == ("dense", 2)
    assert len(body["hits"]) == 2
    assert filenames(body)[0] == "vacation.pdf"
    assert body["hits"][0]["provenance"]["sparse_rank"] is None
    assert "sparse_encode" not in body["trace"]["stages_ms"]


async def test_min_score_leaves_weak_matches_out(api: Api, world: dict[str, Any]) -> None:
    everything = (
        await search(api, world["admin"], world["org"].id, query="holidays", mode="dense")
    ).json()
    best = everything["hits"][0]["score"]

    strict = await search(
        api, world["admin"], world["org"].id, query="holidays", mode="dense", min_score=best
    )

    assert len(everything["hits"]) == 3
    assert filenames(strict.json()) == ["vacation.pdf"]


async def test_a_weight_of_zero_searches_keywords_only(api: Api, world: dict[str, Any]) -> None:
    body = (
        await search(api, world["admin"], world["org"].id, query="1084213", dense_weight=0)
    ).json()

    assert filenames(body) == ["invoice.pdf"]  # the meaning search would add every passage
    assert "dense_embed" not in body["trace"]["stages_ms"]


class ScriptedReranker:
    """Puts the passages in reverse alphabetical order of their file (no model loaded)."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    async def rerank(self, question: str, chunks: Sequence[Any]) -> list[Any]:
        self.seen = [c.document_filename for c in chunks]
        order = sorted(chunks, key=lambda c: c.document_filename, reverse=True)
        return [replace(c, score=10.0 - i) for i, c in enumerate(order)]

    async def aclose(self) -> None:
        return None


async def test_reranking_when_the_server_allows_it(
    api: Api, world: dict[str, Any], api_app: FastAPI, test_settings: Settings
) -> None:
    api_app.state.settings = test_settings.model_copy(
        update={"rag": test_settings.rag.model_copy(update={"rerank_enabled": True})}
    )
    real = api_app.state.reranker
    api_app.state.reranker = reranker = ScriptedReranker()
    try:
        on = await search(api, world["admin"], world["org"].id, query="salaries", final_k=2)
        off = await search(
            api, world["admin"], world["org"].id, query="salaries", rerank=False, final_k=2
        )
    finally:
        api_app.state.reranker = real

    body = on.json()
    assert body["config"]["rerank"] is True
    assert sorted(reranker.seen) == ["invoice.pdf", "payroll.pdf", "vacation.pdf"]
    assert filenames(body) == ["vacation.pdf", "payroll.pdf"]
    assert [h["score"] for h in body["hits"]] == [10.0, 9.0]
    assert body["hits"][1]["provenance"]["rerank_score"] == 9.0
    assert body["hits"][1]["provenance"]["fused_score"] is not None
    assert "rerank" in body["trace"]["stages_ms"]
    assert off.json()["config"]["rerank"] is False
    assert "rerank" not in off.json()["trace"]["stages_ms"]


async def test_reranking_is_refused_where_the_server_does_not_allow_it(
    api: Api, world: dict[str, Any]
) -> None:
    response = await search(api, world["admin"], world["org"].id, query="pay", rerank=True)
    assert (response.status_code, response.json()["error"]["code"]) == (422, "RERANK_DISABLED")


async def test_a_document_being_deleted_is_not_shown(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    async with session_factory() as session:
        await session.execute(
            update(Document)
            .where(Document.id == world["docs"]["payroll"].id)
            .values(status=DocumentStatus.DELETING)
        )
        await session.commit()

    response = await search(api, world["admin"], world["org"].id, query="When are salaries paid?")

    body = response.json()
    assert "payroll.pdf" not in filenames(body)
    assert body["trace"]["counts"]["dropped"] == 1


async def test_an_organization_with_nothing_to_search_gets_empty_results(
    api: Api, session_factory: Factory, world: dict[str, Any]
) -> None:
    empty = await team(session_factory)

    response = await search(api, empty["owner"], empty["org"].id, query="anything")

    assert response.status_code == 200
    body = response.json()
    assert (body["knowledge_base_ids"], body["hits"], body["trace"]["counts"]["candidates"]) == (
        [],
        [],
        0,
    )


async def test_knowledge_bases_needing_a_reindex_are_named(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    old = await create_kb(session_factory, world["org"], name="Old model")
    async with session_factory() as session:
        await session.execute(
            update(KnowledgeBase)
            .where(KnowledgeBase.id == old.id)
            .values(embedding_profile="old-model__768__v1")
        )
        await session.commit()

    body = (await search(api, world["admin"], world["org"].id, query="pay")).json()

    assert body["needs_reindex"] == [str(old.id)]
    assert body["knowledge_base_ids"] == [str(world["kb"].id)]


# --- who may search what --------------------------------------------------------------------


async def test_members_may_not_use_the_search_endpoint(api: Api, world: dict[str, Any]) -> None:
    response = await search(api, world["member"], world["org"].id, query="pay")
    assert (response.status_code, response.json()["error"]["code"]) == (403, "PERMISSION_DENIED")


async def test_unauthenticated_requests_are_refused(api: Api, world: dict[str, Any]) -> None:
    assert (await search(api, None, world["org"].id, query="pay")).status_code == 401


async def test_another_organizations_knowledge_base_in_the_body_is_not_found(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    """The body-level counterpart of the isolation registry's path probes: the same 404
    for another organization's knowledge base as for one that does not exist."""
    other = await team(session_factory)

    foreign = await search(
        api, other["owner"], other["org"].id, query="pay", knowledge_base_ids=[str(world["kb"].id)]
    )
    unknown = await search(
        api, other["owner"], other["org"].id, query="pay", knowledge_base_ids=[str(uuid.uuid4())]
    )

    assert foreign.status_code == unknown.status_code == 404

    def without_request_id(response: Any) -> dict[str, Any]:
        error: dict[str, Any] = dict(response.json()["error"])
        error.pop("request_id", None)  # unique per request by design
        return error

    assert without_request_id(foreign) == without_request_id(unknown)
    assert foreign.json()["error"]["code"] == "KNOWLEDGE_BASE_NOT_FOUND"


async def test_searching_one_knowledge_base_leaves_the_others_out(
    api: Api, world: dict[str, Any], session_factory: Factory, api_app: FastAPI
) -> None:
    second = await create_kb(session_factory, world["org"], name="Second")
    await index_passage(
        session_factory, api_app, second, "bonus", "Salaries include a yearly bonus paid in March."
    )

    only_second = await search(
        api, world["admin"], world["org"].id, query="salaries", knowledge_base_ids=[str(second.id)]
    )

    body = only_second.json()
    assert body["knowledge_base_ids"] == [str(second.id)]
    assert set(filenames(body)) == {"bonus.pdf"}


# --- the request ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"query": ""}, "VALIDATION_ERROR"),
        ({"query": "   "}, "QUERY_EMPTY"),
        ({"query": "x" * 2001}, "VALIDATION_ERROR"),
        ({"query": "ok", "top_k": 5}, "VALIDATION_ERROR"),  # unknown fields are refused
        ({"query": "ok", "mode": "both"}, "VALIDATION_ERROR"),
        ({"query": "ok", "final_k": 0}, "VALIDATION_ERROR"),
        ({"query": "ok", "final_k": 51}, "VALIDATION_ERROR"),
        ({"query": "ok", "top_k_dense": 201}, "VALIDATION_ERROR"),
        ({"query": "ok", "dense_weight": -1}, "VALIDATION_ERROR"),
        ({"query": "ok", "final_k": 31}, "VALIDATION_ERROR"),  # above fused_k (30)
        ({"query": "ok", "dense_weight": 0, "sparse_weight": 0}, "VALIDATION_ERROR"),
        ({"query": "ok", "knowledge_base_ids": []}, "VALIDATION_ERROR"),
    ],
)
async def test_invalid_requests_are_refused(
    api: Api, world: dict[str, Any], body: dict[str, Any], code: str
) -> None:
    response = await search(api, world["admin"], world["org"].id, **body)
    assert (response.status_code, response.json()["error"]["code"]) == (422, code)


async def test_searches_are_rate_limited_per_user(
    api: Api, world: dict[str, Any], api_app: FastAPI
) -> None:
    guard = api_app.state.rate_limits
    guard.search_user = type(guard.search_user)("search_user", 2, 60)

    statuses = [
        (await search(api, world["admin"], world["org"].id, query="pay", mode="sparse")).status_code
        for _ in range(3)
    ]
    other_user = await search(api, world["owner"], world["org"].id, query="pay", mode="sparse")

    assert statuses == [200, 200, 429]
    assert other_user.status_code == 200  # per user, not per organization


async def test_the_question_is_not_logged(api: Api, world: dict[str, Any]) -> None:
    import structlog

    with structlog.testing.capture_logs() as logs:
        await search(api, world["admin"], world["org"].id, query="CONFIDENTIAL merger code Falcon")
    assert "Falcon" not in str(logs)
    assert any(entry["event"] == "search.done" for entry in logs)


# --- metrics (TASK-09.04) -------------------------------------------------------------------


async def test_searches_reach_the_metrics_without_identifying_anyone(
    api: Api, world: dict[str, Any], api_client: Any
) -> None:
    await search(api, world["admin"], world["org"].id, query="Kessler catalogues")

    text = (await api_client.get("/metrics")).text

    assert 'cortex_retrieval_stage_seconds_count{mode="hybrid",stage="hydrate"}' in text
    assert 'cortex_retrieval_stage_seconds_count{mode="hybrid",stage="scope"}' in text
    assert 'cortex_retrieval_searches_total{mode="hybrid",outcome="hits"}' in text
    for private in ("Kessler", str(world["org"].id), str(world["kb"].id), str(world["admin"].id)):
        assert private not in text


async def test_a_refused_scope_is_recorded_as_a_failed_search(
    api: Api, world: dict[str, Any]
) -> None:
    from prometheus_client import REGISTRY

    def errors() -> float:
        labels = {"mode": "sparse", "outcome": "error"}
        return REGISTRY.get_sample_value("cortex_retrieval_searches_total", labels) or 0.0

    before = errors()
    response = await search(
        api,
        world["admin"],
        world["org"].id,
        query="pay",
        mode="sparse",
        knowledge_base_ids=[str(uuid.uuid4())],
    )
    assert response.status_code == 404
    assert errors() == before + 1
