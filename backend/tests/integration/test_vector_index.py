"""The vector index against the real Qdrant (compose: port 16333; CI: a service)
(TASK-07.03).

Every test uses its own collection prefix and removes its collections afterwards.
"""

import asyncio
import math
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.config.settings import QdrantSettings
from app.rag.embeddings.profiles import (
    EmbeddingConfigurationError,
    EmbeddingProfile,
    ProfileRegistry,
)
from app.rag.index import vector_index as vector_index_module
from app.rag.index.vector_index import (
    SETTLE_DELAYS_SECONDS,
    UPSERT_BATCH,
    IndexedChunk,
    SparseVector,
    TenantFilterRequiredError,
    TenantScope,
    VectorIndex,
    VectorIndexError,
    VectorIndexUnavailableError,
)

pytestmark = pytest.mark.anyio

DIMS = 384


@pytest.fixture
def settings() -> Settings:
    base = Settings()
    prefix = f"test_{uuid.uuid4().hex[:10]}_"
    return base.model_copy(
        update={"qdrant": base.qdrant.model_copy(update={"collection_prefix": prefix})}
    )


@pytest.fixture
async def index(settings: Settings) -> AsyncIterator[VectorIndex]:
    index = VectorIndex.create(settings)
    try:
        yield index
    finally:
        await index.aclose()
        await drop_collections(settings)


async def drop_collections(settings: Settings) -> None:
    async with httpx.AsyncClient(base_url=settings.qdrant.url, timeout=10) as client:
        listed = (await client.get("/collections")).json()["result"]["collections"]
        for collection in listed:
            if collection["name"].startswith(settings.qdrant.collection_prefix):
                await client.delete(f"/collections/{collection['name']}")


@pytest.fixture
def profile(index: VectorIndex) -> EmbeddingProfile:
    return index._registry.active


def unit(*hot: int) -> list[float]:
    """A unit vector with weight on the given dimensions."""
    values = [0.0] * DIMS
    for i in hot:
        values[i] = 1.0
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


def chunk(
    org: uuid.UUID,
    kb: uuid.UUID,
    doc: uuid.UUID,
    index: int,
    dense: list[float] | None = None,
    sparse: SparseVector | None = None,
) -> IndexedChunk:
    return IndexedChunk(
        id=uuid.uuid5(doc, str(index)),
        organization_id=org,
        knowledge_base_id=kb,
        document_id=doc,
        chunk_index=index,
        dense=dense or unit(index % DIMS),
        sparse=sparse,
        page_start=1,
        page_end=1,
    )


async def raw(settings: Settings, method: str, path: str, **kwargs: Any) -> httpx.Response:
    async with httpx.AsyncClient(base_url=settings.qdrant.url, timeout=10) as client:
        return await client.request(method, path, **kwargs)


# --- collections ----------------------------------------------------------------------------


async def test_a_collection_is_created_as_specified(
    index: VectorIndex, profile: EmbeddingProfile, settings: Settings
) -> None:
    name = await index.ensure_collection(profile)

    info = (await raw(settings, "GET", f"/collections/{name}")).json()["result"]
    params = info["config"]["params"]
    assert params["vectors"]["dense"] == {"size": DIMS, "distance": "Cosine"} | {
        k: v for k, v in params["vectors"]["dense"].items() if k not in ("size", "distance")
    }
    # No Qdrant IDF: it would be computed over every organization (ADR-033).
    assert params["sparse_vectors"]["sparse"].get("modifier") in (None, "none")
    assert info["config"]["hnsw_config"]["m"] == 0
    assert info["config"]["hnsw_config"]["payload_m"] == 16
    schema = info["payload_schema"]
    assert schema["organization_id"]["data_type"] == "keyword"
    assert schema["organization_id"]["params"]["is_tenant"] is True
    assert {"knowledge_base_id", "document_id"} <= set(schema)


async def test_ensuring_twice_or_concurrently_is_harmless(
    settings: Settings, profile: EmbeddingProfile
) -> None:
    indexes = [VectorIndex.create(settings) for _ in range(3)]
    try:
        names = await asyncio.gather(*(i.ensure_collection(profile) for i in indexes))
        assert len(set(names)) == 1
        assert await indexes[0].ensure_collection(profile) == names[0]
    finally:
        for i in indexes:
            await i.aclose()
        await drop_collections(settings)


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        (
            {
                "vectors": {"dense": {"size": 768, "distance": "Cosine"}},
                "sparse_vectors": {"sparse": {}},
            },
            "holds 768-dimensional",
        ),
        (
            {
                "vectors": {"dense": {"size": DIMS, "distance": "Dot"}},
                "sparse_vectors": {"sparse": {}},
            },
            "not Cosine",
        ),
        ({"vectors": {"dense": {"size": DIMS, "distance": "Cosine"}}}, "no 'sparse' vector"),
        (
            {
                "vectors": {"dense": {"size": DIMS, "distance": "Cosine"}},
                "sparse_vectors": {"sparse": {"modifier": "idf"}},  # collection-wide IDF
            },
            "modifier",
        ),
        ({"vectors": {"size": DIMS, "distance": "Cosine"}}, "no 'dense' vector"),
    ],
)
async def test_an_incompatible_existing_collection_is_refused(
    index: VectorIndex,
    profile: EmbeddingProfile,
    settings: Settings,
    spec: dict[str, Any],
    message: str,
) -> None:
    name = index.collection(profile)
    assert (await raw(settings, "PUT", f"/collections/{name}", json=spec)).status_code == 200

    with pytest.raises(EmbeddingConfigurationError, match=message):
        await index.ensure_collection(profile)


async def test_reads_and_deletes_never_create_a_collection(
    index: VectorIndex, profile: EmbeddingProfile, settings: Settings
) -> None:
    """Before anything was indexed there is no collection: reads find nothing, deletes have
    nothing to do, and neither creates one (deleting from an old profile must not)."""
    scope = TenantScope(uuid.uuid4())
    assert await index.search_dense(profile, scope, unit(1), limit=3) == []
    assert await index.search_sparse(profile, scope, SparseVector((1,), (1.0,)), limit=3) == []
    assert await index.count(profile, scope) == 0
    await index.delete(profile, scope)
    await index.delete_from(profile, scope, first_chunk_index=0)
    await index.delete_points(profile, scope, [uuid.uuid4()])
    await index.delete("retired-model__768__v1", scope)  # by name only
    name = index.collection(profile)
    assert (await raw(settings, "GET", f"/collections/{name}")).status_code == 404


async def test_delete_from_removes_only_the_tail(
    index: VectorIndex, profile: EmbeddingProfile
) -> None:
    org, kb, doc, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await index.upsert(
        profile,
        [chunk(org, kb, doc, i) for i in range(8)] + [chunk(org, kb, other, i) for i in range(8)],
    )

    await index.delete_from(profile, TenantScope(org, document_ids=(doc,)), first_chunk_index=5)

    assert await index.count(profile, TenantScope(org, document_ids=(doc,))) == 5
    assert await index.count(profile, TenantScope(org, document_ids=(other,))) == 8


async def test_a_collection_can_be_removed(
    index: VectorIndex, profile: EmbeddingProfile, settings: Settings
) -> None:
    name = await index.ensure_collection(profile)
    await index.delete_collection(profile)
    await index.delete_collection(profile)  # already gone: fine
    assert (await raw(settings, "GET", f"/collections/{name}")).status_code == 404


# --- points ---------------------------------------------------------------------------------


async def test_upsert_in_batches_and_count(index: VectorIndex, profile: EmbeddingProfile) -> None:
    org, kb, doc = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    points = [chunk(org, kb, doc, i) for i in range(UPSERT_BATCH + 44)]

    await index.upsert(profile, points)

    assert await index.count(profile, TenantScope(org)) == UPSERT_BATCH + 44


async def test_upserting_the_same_ids_replaces_instead_of_duplicating(
    index: VectorIndex, profile: EmbeddingProfile
) -> None:
    org, kb, doc = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await index.upsert(profile, [chunk(org, kb, doc, i) for i in range(10)])
    await index.upsert(profile, [chunk(org, kb, doc, i, dense=unit(200)) for i in range(10)])

    assert await index.count(profile, TenantScope(org)) == 10
    hits = await index.search_dense(profile, TenantScope(org), unit(200), limit=10)
    assert all(math.isclose(h.score, 1.0, abs_tol=1e-4) for h in hits)  # replaced vectors


async def test_counts_and_deletes_stay_inside_their_scope(
    index: VectorIndex, profile: EmbeddingProfile
) -> None:
    org_a, org_b = uuid.uuid4(), uuid.uuid4()
    kb1, kb2, doc1, doc2, doc3 = (uuid.uuid4() for _ in range(5))
    await index.upsert(
        profile,
        [chunk(org_a, kb1, doc1, i) for i in range(3)]
        + [chunk(org_a, kb1, doc2, i) for i in range(4)]
        + [chunk(org_a, kb2, doc3, i) for i in range(5)]
        + [chunk(org_b, kb1, doc1, i + 100) for i in range(6)],  # same kb/doc ids, other org
    )

    assert await index.count(profile, TenantScope(org_a)) == 12
    assert await index.count(profile, TenantScope(org_a, knowledge_base_ids=(kb1,))) == 7
    assert await index.count(profile, TenantScope(org_a, knowledge_base_ids=(kb1, kb2))) == 12
    assert await index.count(profile, TenantScope(org_a, document_ids=(doc2,))) == 4
    assert await index.count(profile, TenantScope(org_b, knowledge_base_ids=(kb1,))) == 6

    await index.delete(profile, TenantScope(org_a, document_ids=(doc1,)))

    assert await index.count(profile, TenantScope(org_a)) == 9
    assert await index.count(profile, TenantScope(org_b)) == 6  # other tenant untouched


async def test_deleting_points_by_id_respects_the_scope(
    index: VectorIndex, profile: EmbeddingProfile
) -> None:
    org_a, org_b, kb, doc = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    a_points = [chunk(org_a, kb, doc, i) for i in range(5)]
    b_point = chunk(org_b, kb, uuid.uuid4(), 0)
    await index.upsert(profile, [*a_points, b_point])

    await index.delete_points(
        profile,
        TenantScope(org_a, document_ids=(doc,)),
        [a_points[3].id, a_points[4].id, b_point.id],
    )
    await index.delete_points(profile, TenantScope(org_a), [])  # nothing to do

    assert await index.count(profile, TenantScope(org_a)) == 3
    assert await index.count(profile, TenantScope(org_b)) == 1  # not in scope: kept


async def test_a_vector_of_the_wrong_size_is_refused(
    index: VectorIndex, profile: EmbeddingProfile
) -> None:
    bad = chunk(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), 0, dense=[1.0] * 10)
    with pytest.raises(EmbeddingConfigurationError, match="10-dimensional"):
        await index.upsert(profile, [bad])


# --- search ---------------------------------------------------------------------------------


async def test_dense_search_finds_the_nearest_within_the_tenant(
    index: VectorIndex, profile: EmbeddingProfile
) -> None:
    org_a, org_b, kb, doc_a, doc_b = (uuid.uuid4() for _ in range(5))
    await index.upsert(
        profile,
        [
            chunk(org_a, kb, doc_a, 0, dense=unit(1, 2)),
            chunk(org_a, kb, doc_a, 1, dense=unit(7)),
            # The best match of all, but in another organization.
            chunk(org_b, kb, doc_b, 0, dense=unit(7)),
        ],
    )

    hits = await index.search_dense(profile, TenantScope(org_a), unit(7), limit=10)

    assert [(h.document_id, h.chunk_index) for h in hits] == [(doc_a, 1), (doc_a, 0)]
    assert hits[0].score > hits[1].score
    assert all(h.payload["organization_id"] == str(org_a) for h in hits)
    assert hits[0].knowledge_base_id == kb


async def test_sparse_search_uses_the_sparse_vectors(
    index: VectorIndex, profile: EmbeddingProfile
) -> None:
    org, kb, doc = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await index.upsert(
        profile,
        [
            chunk(org, kb, doc, 0, sparse=SparseVector((10, 20), (1.0, 1.0))),
            chunk(org, kb, doc, 1, sparse=SparseVector((30,), (1.0,))),
            chunk(org, kb, doc, 2),  # no sparse vector at all
        ],
    )

    hits = await index.search_sparse(
        profile, TenantScope(org), SparseVector((30,), (1.0,)), limit=5
    )

    assert [h.chunk_index for h in hits] == [1]
    assert await index.search_sparse(profile, TenantScope(org), SparseVector((), ()), limit=5) == []


async def test_search_is_narrowed_to_the_knowledge_bases_asked_for(
    index: VectorIndex, profile: EmbeddingProfile
) -> None:
    org, kb1, kb2, doc1, doc2 = (uuid.uuid4() for _ in range(5))
    await index.upsert(
        profile, [chunk(org, kb1, doc1, 0, dense=unit(5)), chunk(org, kb2, doc2, 0, dense=unit(5))]
    )

    hits = await index.search_dense(
        profile, TenantScope(org, knowledge_base_ids=(kb2,)), unit(5), limit=5
    )

    assert [h.knowledge_base_id for h in hits] == [kb2]


# --- refusals before any request ------------------------------------------------------------


class Recorder:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(500)


@pytest.mark.parametrize("scope", [None, {"must": []}, "org", uuid.uuid4()])
async def test_reads_and_deletes_without_a_tenant_scope_are_refused(
    settings: Settings, scope: Any
) -> None:
    recorder = Recorder()
    index = VectorIndex.create(settings, transport=httpx.MockTransport(recorder))
    profile = index._registry.active
    try:
        for operation in (
            index.count(profile, scope),
            index.delete(profile, scope),
            index.delete_points(profile, scope, [uuid.uuid4()]),
            index.search_dense(profile, scope, unit(1), limit=3),
            index.search_sparse(profile, scope, SparseVector((1,), (1.0,)), limit=3),
            index.search_sparse(profile, scope, SparseVector((), ()), limit=3),
        ):
            with pytest.raises(TenantFilterRequiredError):
                await operation
    finally:
        await index.aclose()
    assert recorder.requests == []  # refused before anything was sent


def test_a_scope_cannot_be_built_without_an_organization() -> None:
    with pytest.raises(TenantFilterRequiredError):
        TenantScope(None)  # type: ignore[arg-type]
    with pytest.raises(TenantFilterRequiredError):
        TenantScope(str(uuid.uuid4()))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        TenantScope(uuid.uuid4(), knowledge_base_ids=("kb",))  # type: ignore[arg-type]


# --- failures -------------------------------------------------------------------------------


class FakeQdrant:
    """Answers like Qdrant for a ready collection; the query result is scripted."""

    def __init__(self, points: list[dict[str, Any]]) -> None:
        self.points = points
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.method == "GET":
            params = {
                "vectors": {"dense": {"size": DIMS, "distance": "Cosine"}},
                "sparse_vectors": {"sparse": {}},
            }
            return httpx.Response(200, json={"result": {"config": {"params": params}}})
        if path.endswith("/points/query"):
            return httpx.Response(200, json={"result": {"points": self.points}})
        return httpx.Response(200, json={"result": True})


async def test_a_point_of_another_tenant_in_a_result_is_never_returned(
    settings: Settings,
) -> None:
    """Defence in depth: should the index ever ignore the filter, refuse rather than leak."""
    mine, theirs = uuid.uuid4(), uuid.uuid4()
    leaked = {
        "id": str(uuid.uuid4()),
        "score": 0.9,
        "payload": {
            "organization_id": str(theirs),
            "knowledge_base_id": str(uuid.uuid4()),
            "document_id": str(uuid.uuid4()),
            "chunk_index": 0,
        },
    }
    index = VectorIndex.create(settings, transport=httpx.MockTransport(FakeQdrant([leaked])))
    try:
        with pytest.raises(VectorIndexError, match="another tenant"):
            await index.search_dense(index._registry.active, TenantScope(mine), unit(1), limit=3)
    finally:
        await index.aclose()


async def test_deleting_no_ids_sends_nothing(settings: Settings) -> None:
    fake = FakeQdrant([])
    index = VectorIndex.create(settings, transport=httpx.MockTransport(fake))
    try:
        await index.delete_points(index._registry.active, TenantScope(uuid.uuid4()), [])
    finally:
        await index.aclose()
    assert fake.requests == []


async def test_removing_a_collection_that_is_already_gone_is_fine(settings: Settings) -> None:
    index = VectorIndex.create(
        settings, transport=httpx.MockTransport(lambda request: httpx.Response(404))
    )
    try:
        await index.delete_collection(index._registry.active)
    finally:
        await index.aclose()


@pytest.mark.parametrize(
    "failure",
    [httpx.ConnectError("refused"), httpx.ReadError("reset"), httpx.ConnectTimeout("slow")],
)
async def test_connection_problems_are_temporary(settings: Settings, failure: Exception) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise failure

    index = VectorIndex.create(settings, transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(VectorIndexUnavailableError):
            await index.ensure_collection(index._registry.active)
    finally:
        await index.aclose()


async def test_an_unreachable_index_is_temporary(settings: Settings) -> None:
    down = settings.model_copy(
        update={"qdrant": QdrantSettings(url="http://127.0.0.1:9", timeout_seconds=2)}
    )
    index = VectorIndex.create(down)
    try:
        with pytest.raises(VectorIndexUnavailableError):
            await index.ensure_collection(index._registry.active)
    finally:
        await index.aclose()


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (503, VectorIndexUnavailableError),
        (429, VectorIndexUnavailableError),
        (400, VectorIndexError),
        (403, VectorIndexError),
    ],
)
async def test_http_failures_are_classified(
    settings: Settings, status: int, error: type[Exception]
) -> None:
    index = VectorIndex.create(
        settings, transport=httpx.MockTransport(lambda request: httpx.Response(status))
    )
    try:
        with pytest.raises(error) as caught:
            await index.ensure_collection(index._registry.active)
    finally:
        await index.aclose()
    if error is VectorIndexError:
        assert not isinstance(caught.value, VectorIndexUnavailableError)


async def test_the_api_key_is_sent(settings: Settings) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(404)

    keyed = settings.model_copy(
        update={
            "qdrant": settings.qdrant.model_copy(update={"api_key": SecretStr("qdrant-test-key")})
        }
    )
    index = VectorIndex.create(keyed, transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(VectorIndexError):
            await index.ensure_collection(index._registry.active)
    finally:
        await index.aclose()
    assert seen[0].headers["api-key"] == "qdrant-test-key"


# --- a collection another request is still creating (CI, 2026-12-03) ------------------------


class CreatingElsewhere:
    """Qdrant while a concurrent request creates the collection: not found, then "already
    exists" to our PUT, then `transient` errors on reading it, then its configuration."""

    def __init__(self, profile: EmbeddingProfile, transient: list[int]) -> None:
        self.profile = profile
        self.transient = list(transient)
        self.created = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "PUT" and request.url.path.endswith("/index"):
            return httpx.Response(200, json={"result": {}, "status": "ok"})
        if request.method == "PUT":
            self.created = True
            return httpx.Response(409, json={"status": {"error": "already exists"}})
        if not self.created:
            return httpx.Response(404, json={"status": {"error": "not found"}})
        if self.transient:
            return httpx.Response(self.transient.pop(0), json={"status": {"error": "busy"}})
        params = {
            "vectors": {"dense": {"size": self.profile.dimensions, "distance": "Cosine"}},
            "sparse_vectors": {"sparse": {}},
        }
        return httpx.Response(200, json={"result": {"config": {"params": params}}})


@pytest.fixture
def no_settle_wait(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waits: list[float] = []

    async def record(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(vector_index_module, "_settle_sleep", record)
    return waits


@pytest.mark.parametrize("transient", [[500], [500, 503, 404], [404, 404]])
async def test_a_collection_still_being_created_elsewhere_is_waited_for(
    settings: Settings, transient: list[int], no_settle_wait: list[float]
) -> None:
    profile = ProfileRegistry(settings).active
    qdrant = CreatingElsewhere(profile, transient)
    index = VectorIndex.create(settings, transport=httpx.MockTransport(qdrant))
    try:
        name = await index.ensure_collection(profile)
    finally:
        await index.aclose()
    assert name == index.collection(profile)
    assert no_settle_wait == list(SETTLE_DELAYS_SECONDS[: len(transient)])


async def test_a_collection_that_never_settles_is_an_error(
    settings: Settings, no_settle_wait: list[float]
) -> None:
    profile = ProfileRegistry(settings).active
    for transient, error in ((500, VectorIndexUnavailableError), (404, VectorIndexError)):
        qdrant = CreatingElsewhere(profile, [transient] * 10)
        index = VectorIndex.create(settings, transport=httpx.MockTransport(qdrant))
        try:
            with pytest.raises(error):
                await index.ensure_collection(profile)
        finally:
            await index.aclose()
    assert no_settle_wait == list(SETTLE_DELAYS_SECONDS) * 2  # every wait, then gave up
