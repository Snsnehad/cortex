"""Authorization for retrieval: the scope a caller may search (TASK-08.01)."""

import random
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.errors import ValidationFailedError
from app.core.tenancy import OrgContext
from app.models import KnowledgeBase, OrgRole
from app.rag.embeddings.profiles import ProfileRegistry
from app.rag.retrieval.scope import (
    MAX_KNOWLEDGE_BASES_PER_SEARCH,
    EmptySearchScopeError,
    KnowledgeBaseNeedsReindexError,
    SearchScope,
    resolve_search_scope,
)
from app.services.knowledge_bases import KnowledgeBaseNotFoundError
from tests.integration.api_helpers import team
from tests.integration.factories import create_kb

pytestmark = pytest.mark.anyio

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
def registry(test_settings: Settings) -> ProfileRegistry:
    return ProfileRegistry(test_settings)


async def org_with_kbs(
    factory: Factory, count: int, role: OrgRole = OrgRole.MEMBER
) -> dict[str, Any]:
    t = await team(factory)
    t["kbs"] = [await create_kb(factory, t["org"]) for _ in range(count)]
    user = t["member"] if role is OrgRole.MEMBER else t["owner"]
    t["ctx"] = OrgContext(organization_id=t["org"].id, user=user, role=role)
    return t


async def set_kb(factory: Factory, kb: KnowledgeBase, **values: Any) -> None:
    async with factory() as session:
        await session.execute(
            update(KnowledgeBase).where(KnowledgeBase.id == kb.id).values(**values)
        )
        await session.commit()


async def resolve(
    factory: Factory, ctx: OrgContext, registry: ProfileRegistry, ids: Any = None
) -> SearchScope:
    async with factory() as session:
        return await resolve_search_scope(session, ctx, registry, ids)


# --- the organization's knowledge bases, and only those ------------------------------------


async def test_a_member_searches_all_live_knowledge_bases_of_their_organization(
    session_factory: Factory, registry: ProfileRegistry
) -> None:
    mine = await org_with_kbs(session_factory, 3)
    theirs = await org_with_kbs(session_factory, 2)

    scope = await resolve(session_factory, mine["ctx"], registry)

    assert scope.organization_id == mine["org"].id
    assert set(scope.knowledge_base_ids) == {kb.id for kb in mine["kbs"]}
    assert not set(scope.knowledge_base_ids) & {kb.id for kb in theirs["kbs"]}
    assert scope.profile == registry.active
    tenant = scope.tenant
    assert tenant.organization_id == mine["org"].id
    assert set(tenant.knowledge_base_ids) == {kb.id for kb in mine["kbs"]}
    must = tenant.to_filter()["must"]
    assert must[0] == {"key": "organization_id", "match": {"value": str(mine["org"].id)}}
    assert {"key": must[1]["key"]} == {"key": "knowledge_base_id"}


async def test_deleted_knowledge_bases_are_never_searched(
    session_factory: Factory, registry: ProfileRegistry
) -> None:
    t = await org_with_kbs(session_factory, 2)
    gone, kept = t["kbs"]
    await set_kb(session_factory, gone, deleted_at=datetime.now(UTC))

    assert (await resolve(session_factory, t["ctx"], registry)).knowledge_base_ids == (kept.id,)
    with pytest.raises(KnowledgeBaseNotFoundError):
        await resolve(session_factory, t["ctx"], registry, [gone.id])


@pytest.mark.parametrize("seed", range(20))
async def test_another_organizations_knowledge_base_never_appears(
    session_factory: Factory, registry: ProfileRegistry, seed: int
) -> None:
    """Whatever the mix of organizations and asks, the scope holds only the caller's own
    live knowledge bases (the plan's acceptance test, on random data)."""
    rng = random.Random(seed)
    orgs = [await org_with_kbs(session_factory, rng.randint(0, 3)) for _ in range(3)]
    caller = rng.choice(orgs)
    own = {kb.id for kb in caller["kbs"]}
    everything = [kb.id for o in orgs for kb in o["kbs"]]
    ask = rng.sample(everything, rng.randint(1, len(everything))) if everything else None
    if rng.random() < 0.4:
        ask = None

    try:
        scope = await resolve(session_factory, caller["ctx"], registry, ask)
    except KnowledgeBaseNotFoundError:
        assert ask is not None
        assert set(ask) - own  # refused only because something foreign was asked for
        return
    assert set(scope.knowledge_base_ids) <= own
    assert scope.organization_id == caller["org"].id
    if ask is None:
        assert set(scope.knowledge_base_ids) == own


# --- asking for specific knowledge bases ----------------------------------------------------


async def test_asking_for_own_knowledge_bases_gives_exactly_those(
    session_factory: Factory, registry: ProfileRegistry
) -> None:
    t = await org_with_kbs(session_factory, 3)
    a, b, _ = t["kbs"]

    scope = await resolve(session_factory, t["ctx"], registry, [b.id, a.id, b.id])

    assert scope.knowledge_base_ids == (b.id, a.id)  # as asked, duplicates removed


@pytest.mark.parametrize("foreign", ["other_org", "unknown"])
async def test_one_foreign_or_unknown_id_refuses_the_whole_request(
    session_factory: Factory, registry: ProfileRegistry, foreign: str
) -> None:
    """All or nothing: answering for the own ids only would reveal which ids exist."""
    mine = await org_with_kbs(session_factory, 1)
    other = await org_with_kbs(session_factory, 1)
    foreign_id = other["kbs"][0].id if foreign == "other_org" else uuid.uuid4()

    with pytest.raises(KnowledgeBaseNotFoundError) as caught:
        await resolve(session_factory, mine["ctx"], registry, [mine["kbs"][0].id, foreign_id])
    assert caught.value.code == "KNOWLEDGE_BASE_NOT_FOUND"
    assert str(foreign_id) not in str(caught.value.details)


async def test_the_organization_always_comes_from_the_caller(
    session_factory: Factory, registry: ProfileRegistry
) -> None:
    """Even asked by id, another organization's knowledge base is not found for the caller,
    and its own members find it."""
    mine = await org_with_kbs(session_factory, 0)
    other = await org_with_kbs(session_factory, 1)
    kb = other["kbs"][0]

    with pytest.raises(KnowledgeBaseNotFoundError):
        await resolve(session_factory, mine["ctx"], registry, [kb.id])
    assert (await resolve(session_factory, other["ctx"], registry, [kb.id])).knowledge_base_ids == (
        kb.id,
    )


# --- embedding profiles ---------------------------------------------------------------------


async def test_knowledge_bases_of_another_profile_are_reported_not_searched(
    session_factory: Factory, registry: ProfileRegistry
) -> None:
    t = await org_with_kbs(session_factory, 2)
    old, current = t["kbs"]
    await set_kb(session_factory, old, embedding_profile="old-model__768__v1")

    scope = await resolve(session_factory, t["ctx"], registry)

    assert scope.knowledge_base_ids == (current.id,)
    assert scope.needs_reindex == (old.id,)


async def test_asking_for_a_knowledge_base_of_another_profile_is_refused(
    session_factory: Factory, registry: ProfileRegistry
) -> None:
    t = await org_with_kbs(session_factory, 2)
    old, current = t["kbs"]
    await set_kb(session_factory, old, embedding_profile="old-model__768__v1")

    with pytest.raises(KnowledgeBaseNeedsReindexError) as caught:
        await resolve(session_factory, t["ctx"], registry, [current.id, old.id])
    assert caught.value.code == "EMBEDDING_PROFILE_MISMATCH"
    assert caught.value.details == {"knowledge_base_ids": [str(old.id)]}


# --- nothing to search ----------------------------------------------------------------------


async def test_nothing_to_search_never_becomes_a_filter_for_everything(
    session_factory: Factory, registry: ProfileRegistry
) -> None:
    t = await org_with_kbs(session_factory, 1)
    await set_kb(session_factory, t["kbs"][0], deleted_at=datetime.now(UTC))

    scope = await resolve(session_factory, t["ctx"], registry)

    assert scope.empty
    with pytest.raises(EmptySearchScopeError):
        _ = scope.tenant


# --- limits and hygiene ---------------------------------------------------------------------


async def test_too_many_or_an_empty_list_of_knowledge_bases_is_invalid(
    session_factory: Factory, registry: ProfileRegistry
) -> None:
    t = await org_with_kbs(session_factory, 0)
    too_many = [uuid.uuid4() for _ in range(MAX_KNOWLEDGE_BASES_PER_SEARCH + 1)]
    with pytest.raises(ValidationFailedError, match="At most"):
        await resolve(session_factory, t["ctx"], registry, too_many)
    with pytest.raises(ValidationFailedError, match="at least one"):
        await resolve(session_factory, t["ctx"], registry, [])


async def test_the_callers_user_is_still_usable_afterwards(
    session_factory: Factory, registry: ProfileRegistry
) -> None:
    """The read ends with commit(), not rollback(): rollback would expire ctx.user and the
    next access would need a lazy (sync) load in async code."""
    t = await org_with_kbs(session_factory, 1)
    async with session_factory() as session:
        session.add(t["ctx"].user)
        await resolve_search_scope(session, t["ctx"], registry)
        assert t["ctx"].user.email  # no MissingGreenlet
