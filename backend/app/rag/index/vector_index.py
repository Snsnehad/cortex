"""The vector index over Qdrant's REST API (TASK-07.03).

Plain httpx instead of qdrant-client: importing the official client costs ~79 MiB per
process (its generated models), and we need a handful of calls (ADR-027).

**Tenant isolation.** Every read and delete takes a ``TenantScope``, which cannot exist
without an organization id; anything else is refused before a request is sent
(``TenantFilterRequiredError``). The organization is always a ``must`` condition, so a
query can never reach another tenant's points, however close their vectors are.

**Collections.** One per embedding profile (``ProfileRegistry.collection_name``), with a
dense cosine vector of the profile's size (``dense``) and a sparse vector **without**
Qdrant's IDF modifier (``sparse``, BM25 term weights, TASK-07.04): Qdrant's IDF would be
computed over every organization's chunks, so the query carries per-scope IDF weights
computed from PostgreSQL instead (TASK-08.06, ADR-033). Payload indexes on
``organization_id`` (marked as the tenant), ``knowledge_base_id`` and ``document_id``; HNSW
graphs are built per tenant (``payload_m``) instead of one global graph (``m: 0``), as Qdrant
recommends for multitenancy: unfiltered searches are never made.

**Payload.** Ids and positions only (ADR-002): chunk text stays in PostgreSQL.

**Errors.** Timeouts, connection failures, 429 and 5xx: ``VectorIndexUnavailableError``
(retry later). Any other unexpected response: ``VectorIndexError``.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import anyio
import httpx

from app.config.settings import Settings
from app.core.logging import get_logger
from app.rag.embeddings.base import SparseVector, Vector
from app.rag.embeddings.profiles import (
    EmbeddingConfigurationError,
    EmbeddingProfile,
    ProfileRegistry,
)

logger = get_logger("cortex.index")

__all__ = ["SparseVector"]  # re-exported: points and queries take it

DENSE = "dense"
SPARSE = "sparse"
UPSERT_BATCH = 256
FACET_LIMIT = 100_000  # distinct values per facet request (ids only, so cheap)
TENANT_FIELD = "organization_id"
KEYWORD_FIELDS = ("knowledge_base_id", "document_id")
RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})


class VectorIndexError(Exception):
    """An unexpected answer from the vector index (permanent for this request)."""


class VectorIndexUnavailableError(VectorIndexError):
    """The vector index is down, busy or slow: retry later."""


class TenantFilterRequiredError(ValueError):
    """A read or delete without an organization: refused, never sent."""


@dataclass(frozen=True, slots=True)
class TenantScope:
    """Which points an operation may touch: always one organization, optionally narrowed
    to knowledge bases and documents (any of the listed ones)."""

    organization_id: uuid.UUID
    knowledge_base_ids: tuple[uuid.UUID, ...] = ()
    document_ids: tuple[uuid.UUID, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.organization_id, uuid.UUID):
            raise TenantFilterRequiredError("an organization id (UUID) is required")
        for value in (*self.knowledge_base_ids, *self.document_ids):
            if not isinstance(value, uuid.UUID):
                raise TypeError("knowledge base and document ids must be UUIDs")

    def to_filter(self) -> dict[str, Any]:
        must: list[dict[str, Any]] = [_match(TENANT_FIELD, [self.organization_id])]
        if self.knowledge_base_ids:
            must.append(_match("knowledge_base_id", self.knowledge_base_ids))
        if self.document_ids:
            must.append(_match("document_id", self.document_ids))
        return {"must": must}


def _match(key: str, values: Sequence[uuid.UUID]) -> dict[str, Any]:
    if len(values) == 1:
        return {"key": key, "match": {"value": str(values[0])}}
    return {"key": key, "match": {"any": [str(v) for v in values]}}


def _require_scope(scope: object) -> TenantScope:
    if not isinstance(scope, TenantScope):
        raise TenantFilterRequiredError("vector index reads and deletes need a TenantScope")
    return scope


@dataclass(frozen=True, slots=True)
class IndexedChunk:
    """One point: a chunk's vectors and the ids needed to filter and to find it in PG."""

    id: uuid.UUID
    organization_id: uuid.UUID
    knowledge_base_id: uuid.UUID
    document_id: uuid.UUID
    chunk_index: int
    dense: Vector
    sparse: SparseVector | None = None
    page_start: int | None = None
    page_end: int | None = None

    def to_json(self) -> dict[str, Any]:
        vectors: dict[str, Any] = {DENSE: self.dense}
        if self.sparse is not None and self.sparse.indices:
            vectors[SPARSE] = self.sparse.to_json()
        return {
            "id": str(self.id),
            "vector": vectors,
            "payload": {
                "organization_id": str(self.organization_id),
                "knowledge_base_id": str(self.knowledge_base_id),
                "document_id": str(self.document_id),
                "chunk_index": self.chunk_index,
                "page_start": self.page_start,
                "page_end": self.page_end,
            },
        }


@dataclass(frozen=True, slots=True)
class Hit:
    id: uuid.UUID
    score: float
    document_id: uuid.UUID
    knowledge_base_id: uuid.UUID
    chunk_index: int
    payload: Mapping[str, Any] = field(default_factory=dict)


# Waits before re-reading a collection that a concurrent request is still creating.
SETTLE_DELAYS_SECONDS = (0.05, 0.1, 0.2, 0.4, 0.8)
_settle_sleep = anyio.sleep  # replaceable in tests


class VectorIndex:
    def __init__(self, client: httpx.AsyncClient, registry: ProfileRegistry) -> None:
        self._client = client
        self._registry = registry
        self._ensured: set[str] = set()

    @classmethod
    def create(
        cls, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> "VectorIndex":
        qdrant = settings.qdrant
        headers = {"api-key": qdrant.api_key.get_secret_value()} if qdrant.api_key else {}
        client = httpx.AsyncClient(
            base_url=qdrant.url.rstrip("/") + "/",
            headers=headers,
            timeout=qdrant.timeout_seconds,
            transport=transport,
        )
        return cls(client, ProfileRegistry(settings))

    async def aclose(self) -> None:
        await self._client.aclose()

    def collection(self, profile: EmbeddingProfile | str) -> str:
        """A profile (or just its name: deleting from an old profile's collection)."""
        return self._registry.collection_name(profile)

    # --- collections ----------------------------------------------------------------------

    async def ensure_collection(self, profile: EmbeddingProfile) -> str:
        """Create the profile's collection if missing, check it if present, and make sure
        its payload indexes exist. Safe to call concurrently and repeatedly."""
        name = self.collection(profile)
        if name in self._ensured:
            return name
        config = await self._collection_config(name)
        if config is None:
            created = await self._request(
                "PUT", f"collections/{name}", json=self._collection_spec(profile), ok=(409,)
            )
            if created.status_code != 409:
                logger.info("index.collection_created", collection=name, profile=profile.name)
            config = await self._settled_config(name)  # ours or a concurrent creator's
        self._check_config(profile, name, config)
        for field_name, schema in self._payload_indexes():
            await self._request(
                "PUT",
                f"collections/{name}/index",
                params={"wait": "true"},
                json={"field_name": field_name, "field_schema": schema},
            )
        self._ensured.add(name)
        return name

    async def delete_collection(self, profile: EmbeddingProfile | str) -> None:
        """Remove a profile's whole collection (old profiles after a reindex; tests)."""
        name = self.collection(profile)
        await self._request("DELETE", f"collections/{name}", ok=(404,))
        self._ensured.discard(name)

    @staticmethod
    def _collection_spec(profile: EmbeddingProfile) -> dict[str, Any]:
        return {
            "vectors": {DENSE: {"size": profile.dimensions, "distance": "Cosine"}},
            "sparse_vectors": {SPARSE: {}},  # no modifier: IDF comes with the query
            "hnsw_config": {"payload_m": 16, "m": 0},
        }

    @staticmethod
    def _payload_indexes() -> list[tuple[str, dict[str, Any]]]:
        return [
            (TENANT_FIELD, {"type": "keyword", "is_tenant": True}),
            *((name, {"type": "keyword"}) for name in KEYWORD_FIELDS),
        ]

    async def _settled_config(self, name: str) -> dict[str, Any]:
        """The configuration of a collection that was just created, by us or by a concurrent
        caller. While another request is still creating it, Qdrant may briefly answer 500 or
        404 (seen in CI, 2026-12-03): read again after short waits before giving up."""
        for attempt, delay in enumerate((*SETTLE_DELAYS_SECONDS, None)):
            try:
                config = await self._collection_config(name)
            except VectorIndexUnavailableError:
                if delay is None:
                    raise
                config = None
            if config is not None:
                if attempt:
                    logger.info("index.collection_settled", collection=name, attempts=attempt + 1)
                return config
            if delay is None:
                break
            await _settle_sleep(delay)
        raise VectorIndexError(f"collection {name!r} was not created")

    async def _collection_config(self, name: str) -> dict[str, Any] | None:
        response = await self._request("GET", f"collections/{name}", ok=(404,))
        if response.status_code == 404:
            return None
        params = self._result(response).get("config", {}).get("params", {})
        return params if isinstance(params, dict) else {}

    def _check_config(self, profile: EmbeddingProfile, name: str, params: dict[str, Any]) -> None:
        dense = (params.get("vectors") or {}).get(DENSE)
        if not isinstance(dense, dict) or "size" not in dense:
            raise EmbeddingConfigurationError(
                f"Collection {name!r} has no {DENSE!r} vector; it was not created by Cortex."
            )
        self._registry.check_collection(profile, int(dense["size"]))
        if dense.get("distance") != "Cosine":
            raise EmbeddingConfigurationError(
                f"Collection {name!r} uses {dense.get('distance')} distance, not Cosine."
            )
        sparse = (params.get("sparse_vectors") or {}).get(SPARSE)
        if not isinstance(sparse, dict):
            raise EmbeddingConfigurationError(f"Collection {name!r} has no {SPARSE!r} vector.")
        if sparse.get("modifier") not in (None, "none"):
            # Qdrant's collection-wide IDF would mix organizations' statistics (ADR-033).
            raise EmbeddingConfigurationError(
                f"Collection {name!r} applies Qdrant's {sparse.get('modifier')!r} modifier to "
                f"{SPARSE!r}; keyword IDF must come per search scope. Use a new profile version."
            )

    # --- points ---------------------------------------------------------------------------

    async def upsert(self, profile: EmbeddingProfile, chunks: Sequence[IndexedChunk]) -> None:
        """Insert or replace points (same id: replaced, so re-indexing never duplicates)."""
        name = await self.ensure_collection(profile)
        for chunk in chunks:
            if len(chunk.dense) != profile.dimensions:
                raise EmbeddingConfigurationError(
                    f"A {len(chunk.dense)}-dimensional vector cannot go into profile "
                    f"{profile.name!r} ({profile.dimensions} dimensions)."
                )
        for start in range(0, len(chunks), UPSERT_BATCH):
            batch = chunks[start : start + UPSERT_BATCH]
            await self._request(
                "PUT",
                f"collections/{name}/points",
                params={"wait": "true"},
                json={"points": [chunk.to_json() for chunk in batch]},
            )

    async def delete(self, profile: EmbeddingProfile | str, scope: TenantScope) -> None:
        """Delete every point in ``scope`` (e.g. one document's). Reads and deletes never
        create a collection: a missing one simply holds nothing."""
        scope = _require_scope(scope)
        await self._delete_where(profile, scope.to_filter())

    async def delete_from(
        self, profile: EmbeddingProfile | str, scope: TenantScope, first_chunk_index: int
    ) -> None:
        """Delete the points in ``scope`` whose ``chunk_index`` is ``first_chunk_index`` or
        more: the leftovers of a document that now has fewer chunks (or of an attempt that
        stopped half way)."""
        scope = _require_scope(scope)
        selector = scope.to_filter()
        selector["must"].append({"key": "chunk_index", "range": {"gte": first_chunk_index}})
        await self._delete_where(profile, selector)

    async def _delete_where(
        self, profile: EmbeddingProfile | str, selector: dict[str, Any]
    ) -> None:
        await self._request(
            "POST",
            f"collections/{self.collection(profile)}/points/delete",
            params={"wait": "true"},
            json={"filter": selector},
            ok=(404,),
        )

    async def delete_points(
        self, profile: EmbeddingProfile | str, scope: TenantScope, ids: Sequence[uuid.UUID]
    ) -> None:
        """Delete these points, but only those inside ``scope`` (stale chunks of a document
        that shrank)."""
        scope = _require_scope(scope)
        if not ids:
            return
        selector = scope.to_filter()
        selector["must"].append({"has_id": [str(i) for i in ids]})
        await self._delete_where(profile, selector)

    async def document_point_counts(
        self, profile: EmbeddingProfile | str, scope: TenantScope
    ) -> dict[uuid.UUID, int]:
        """Points per document inside ``scope`` (one request: Qdrant's facet counts on the
        indexed ``document_id``). Used to check the index against PostgreSQL."""
        scope = _require_scope(scope)
        hits = await self._facet(profile, "document_id", scope.to_filter())
        return {uuid.UUID(value): count for value, count in hits.items()}

    async def organizations_with_points(self, profile: EmbeddingProfile | str) -> list[uuid.UUID]:
        """**Maintenance only**: which organizations have any points in the collection (ids
        only, no content). The one call without a tenant scope: the consistency check needs
        it to find points of organizations that no longer have documents in PostgreSQL."""
        hits = await self._facet(profile, TENANT_FIELD, None)
        return sorted(uuid.UUID(value) for value in hits)

    async def _facet(
        self, profile: EmbeddingProfile | str, key: str, selector: dict[str, Any] | None
    ) -> dict[str, int]:
        body: dict[str, Any] = {"key": key, "limit": FACET_LIMIT, "exact": True}
        if selector is not None:
            body["filter"] = selector
        response = await self._request(
            "POST", f"collections/{self.collection(profile)}/facet", json=body, ok=(404,)
        )
        if response.status_code == 404:
            return {}
        hits = self._result(response).get("hits", [])
        if len(hits) >= FACET_LIMIT:
            logger.warning("index.facet_truncated", key=key, limit=FACET_LIMIT)
        # Qdrant keeps listing a value with count 0 after all its points are deleted.
        return {str(hit["value"]): int(hit["count"]) for hit in hits if int(hit["count"]) > 0}

    async def count(self, profile: EmbeddingProfile | str, scope: TenantScope) -> int:
        scope = _require_scope(scope)
        response = await self._request(
            "POST",
            f"collections/{self.collection(profile)}/points/count",
            json={"filter": scope.to_filter(), "exact": True},
            ok=(404,),
        )
        if response.status_code == 404:
            return 0
        return int(self._result(response)["count"])

    async def search_dense(
        self, profile: EmbeddingProfile, scope: TenantScope, vector: Vector, *, limit: int
    ) -> list[Hit]:
        return await self._query(profile, scope, DENSE, vector, limit)

    async def search_sparse(
        self, profile: EmbeddingProfile, scope: TenantScope, vector: SparseVector, *, limit: int
    ) -> list[Hit]:
        if not vector.indices:
            _require_scope(scope)
            return []
        return await self._query(profile, scope, SPARSE, vector.to_json(), limit)

    async def _query(
        self, profile: EmbeddingProfile, scope: TenantScope, using: str, query: Any, limit: int
    ) -> list[Hit]:
        scope = _require_scope(scope)
        if limit < 1:
            raise ValueError("limit must be at least 1")
        response = await self._request(
            "POST",
            f"collections/{self.collection(profile)}/points/query",
            json={
                "query": query,
                "using": using,
                "filter": scope.to_filter(),
                "limit": limit,
                "with_payload": True,
            },
            ok=(404,),
        )
        if response.status_code == 404:  # no collection yet: nothing indexed
            return []
        hits = []
        for point in self._result(response).get("points", []):
            payload = point.get("payload") or {}
            if payload.get(TENANT_FIELD) != str(scope.organization_id):
                # Cannot happen with the filter above; refuse rather than leak if it ever does.
                raise VectorIndexError("the vector index returned a point of another tenant")
            hits.append(
                Hit(
                    id=uuid.UUID(str(point["id"])),
                    score=float(point["score"]),
                    document_id=uuid.UUID(payload["document_id"]),
                    knowledge_base_id=uuid.UUID(payload["knowledge_base_id"]),
                    chunk_index=int(payload["chunk_index"]),
                    payload=payload,
                )
            )
        return hits

    # --- HTTP -----------------------------------------------------------------------------

    async def _request(
        self, method: str, path: str, *, ok: Sequence[int] = (), **kwargs: Any
    ) -> httpx.Response:
        try:
            response = await self._client.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            raise VectorIndexUnavailableError("The vector index timed out.") from exc
        except httpx.TransportError as exc:
            raise VectorIndexUnavailableError("The vector index could not be reached.") from exc
        if response.status_code in ok or response.is_success:
            return response
        if response.status_code in RETRYABLE_STATUS:
            raise VectorIndexUnavailableError(
                f"The vector index is unavailable (HTTP {response.status_code})."
            )
        logger.warning(
            "index.request_refused", method=method, path=path, status=response.status_code
        )
        raise VectorIndexError(
            f"The vector index refused {method} {path} ({response.status_code})."
        )

    @staticmethod
    def _result(response: httpx.Response) -> dict[str, Any]:
        try:
            result = response.json()["result"]
        except (ValueError, KeyError, TypeError) as exc:
            raise VectorIndexError("The vector index returned an unexpected response.") from exc
        if not isinstance(result, dict):
            raise VectorIndexError("The vector index returned an unexpected response.")
        return result
