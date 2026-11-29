"""Authorization for retrieval: what a caller may search (TASK-08.01).

Every search runs inside a ``SearchScope`` resolved here, from PostgreSQL, for the caller's
``OrgContext``; the vector index only ever sees the resulting ``TenantScope``. The rules:

* The organization comes from the authenticated context (the membership checked for this
  request), never from the request body.
* Every member may search every live knowledge base of the organization (ADR-010 has no
  per-knowledge-base permissions). Deleted knowledge bases are never searchable.
* Without a list, the scope is all live knowledge bases of the organization that use the
  active embedding profile; those pinned to another profile are left out and reported
  (``needs_reindex``): their vectors are not in the active collection.
* With a list, it is all or nothing: if any id is unknown, deleted or another
  organization's, the whole request is a 404 ``KNOWLEDGE_BASE_NOT_FOUND`` (never a partial
  answer that would reveal which ids exist). A listed knowledge base of another profile is
  refused with ``EMBEDDING_PROFILE_MISMATCH``.
* **An empty result stays empty.** A ``TenantScope`` without knowledge base ids means
  "the whole organization" (including deleted knowledge bases), so an empty scope can
  never be turned into one: ``SearchScope.tenant`` refuses, and callers return no hits.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, ValidationFailedError
from app.core.tenancy import OrgContext
from app.models import KnowledgeBase
from app.rag.embeddings.profiles import EmbeddingProfile, ProfileMismatchError, ProfileRegistry
from app.rag.index.vector_index import TenantScope
from app.services.knowledge_bases import KnowledgeBaseNotFoundError

MAX_KNOWLEDGE_BASES_PER_SEARCH = 50


class EmptySearchScopeError(RuntimeError):
    """Asked for a filter of a scope with nothing in it: a bug in the caller."""


class KnowledgeBaseNeedsReindexError(ConflictError):
    default_code = ProfileMismatchError.code
    default_message = "This knowledge base must be reindexed before it can be searched."


@dataclass(frozen=True, slots=True)
class SearchScope:
    organization_id: uuid.UUID
    profile: EmbeddingProfile
    knowledge_base_ids: tuple[uuid.UUID, ...]
    # Live knowledge bases left out because they use another embedding profile.
    needs_reindex: tuple[uuid.UUID, ...] = ()

    @property
    def empty(self) -> bool:
        return not self.knowledge_base_ids

    @property
    def tenant(self) -> TenantScope:
        """The mandatory filter for the vector index: the organization **and** the
        knowledge bases, always both."""
        if self.empty:
            raise EmptySearchScopeError("an empty search scope has no filter; return no hits")
        return TenantScope(self.organization_id, knowledge_base_ids=self.knowledge_base_ids)


async def resolve_search_scope(
    session: AsyncSession,
    ctx: OrgContext,
    registry: ProfileRegistry,
    knowledge_base_ids: Sequence[uuid.UUID] | None = None,
) -> SearchScope:
    """The knowledge bases ``ctx`` may search, as asked (``None``: all of them)."""
    profile = registry.active
    requested = None if knowledge_base_ids is None else tuple(dict.fromkeys(knowledge_base_ids))
    if requested is not None and len(requested) > MAX_KNOWLEDGE_BASES_PER_SEARCH:
        raise ValidationFailedError(
            f"At most {MAX_KNOWLEDGE_BASES_PER_SEARCH} knowledge bases can be searched at once."
        )
    if requested == ():
        raise ValidationFailedError("Name at least one knowledge base, or none to search all.")

    query = select(KnowledgeBase.id, KnowledgeBase.embedding_profile).where(
        KnowledgeBase.organization_id == ctx.organization_id,
        KnowledgeBase.deleted_at.is_(None),
    )
    if requested is not None:
        query = query.where(KnowledgeBase.id.in_(requested))
    rows = (await session.execute(query.order_by(KnowledgeBase.id))).all()
    # Read-only: end the transaction with commit(), which keeps ctx.user loaded.
    await session.commit()

    found = {row.id: row.embedding_profile for row in rows}
    if requested is not None:
        if any(kb_id not in found for kb_id in requested):
            raise KnowledgeBaseNotFoundError  # all or nothing: no partial answers
        mismatched = [kb_id for kb_id in requested if found[kb_id] != profile.name]
        if mismatched:
            raise KnowledgeBaseNeedsReindexError(
                details={"knowledge_base_ids": [str(i) for i in mismatched]}
            )
        searchable = list(requested)
        stale: list[uuid.UUID] = []
    else:
        searchable = [kb_id for kb_id, name in found.items() if name == profile.name]
        stale = [kb_id for kb_id, name in found.items() if name != profile.name]
    return SearchScope(
        organization_id=ctx.organization_id,
        profile=profile,
        knowledge_base_ids=tuple(searchable),
        needs_reindex=tuple(stale),
    )
