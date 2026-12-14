"""The demo data seed (TASK-13.04): what the analytics pages read, idempotent, contained."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.config.settings import Environment
from app.models import (
    Conversation,
    Document,
    DocumentStatus,
    KnowledgeBase,
    Message,
    MessageRole,
    Organization,
    OrganizationMembership,
    OrgRole,
    UsageEvent,
    UsageEventType,
    User,
)
from app.services.organizations import OrganizationService
from scripts import seed_demo
from scripts.seed_demo import DEMO_ORG_ID, DEMO_PROFILE, SeedRefusedError, seed

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 14, 15, 30, tzinfo=UTC)
# A test value for a test database, generated per run.
PASSWORD = f"demo-{uuid.uuid4().hex}"
EMAIL = "demo-seed@example.com"


async def count(session: AsyncSession, model: Any, *where: Any) -> int:
    return int(await session.scalar(select(func.count()).select_from(model).where(*where)) or 0)


async def seeded_counts(factory: async_sessionmaker[AsyncSession]) -> dict[str, int]:
    async with factory() as session:
        return {
            "kbs": await count(
                session, KnowledgeBase, KnowledgeBase.organization_id == DEMO_ORG_ID
            ),
            "documents": await count(session, Document, Document.organization_id == DEMO_ORG_ID),
            "conversations": await count(
                session, Conversation, Conversation.organization_id == DEMO_ORG_ID
            ),
            "messages": await count(
                session,
                Message,
                Message.conversation_id.in_(
                    select(Conversation.id).where(Conversation.organization_id == DEMO_ORG_ID)
                ),
            ),
            "usage": await count(session, UsageEvent, UsageEvent.organization_id == DEMO_ORG_ID),
        }


async def test_the_seed_creates_the_demo_and_the_analytics_endpoints_show_it(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    api_client: httpx.AsyncClient,
) -> None:
    result = await seed(
        session_factory, test_settings, email=EMAIL, password=PASSWORD, now=datetime.now(UTC)
    )

    assert result.created
    assert not result.replaced
    assert result.knowledge_bases == 3
    assert result.documents == 36
    assert result.questions > 150
    login = await api_client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    base = f"/api/v1/orgs/{DEMO_ORG_ID}/analytics"
    to = datetime.now(UTC).date()
    period = {"from": (to - timedelta(days=89)).isoformat(), "to": to.isoformat()}

    usage = (await api_client.get(f"{base}/usage", params=period, headers=headers)).json()
    documents = (await api_client.get(f"{base}/documents", params=period, headers=headers)).json()
    retrieval = (await api_client.get(f"{base}/retrieval", params=period, headers=headers)).json()

    assert usage["totals"]["events"] == result.usage_events
    kinds = {row["event_type"] for row in usage["series"]}
    assert kinds == {"DOC_EMBEDDING", "QUERY_EMBEDDING", "LLM_COMPLETION", "QUERY_REWRITE"}
    by_status = documents["by_status"]
    assert by_status["READY"] + by_status["FAILED"] == 36
    assert by_status["FAILED"] >= 1
    assert documents["processing_ms"]["count"] == by_status["READY"]
    assert documents["failures"]
    assert sum(day["questions"] for day in retrieval["questions_per_day"]) == result.questions
    outcomes = retrieval["outcomes"]
    assert outcomes["answered"] > outcomes["not_found"] > 0
    assert outcomes["failed"] > 0
    assert (
        retrieval["latency_ms"]["generation"]["p50"] > retrieval["latency_ms"]["retrieval"]["p50"]
    )
    assert retrieval["latency_ms"]["rerank"]["count"] == 0


async def test_history_spreads_over_ninety_days_and_grows(
    session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    await seed(session_factory, test_settings, email=EMAIL, password=PASSWORD, now=NOW)

    async with session_factory() as session:
        times = list(
            await session.scalars(
                select(Message.created_at)
                .join(Conversation, Conversation.id == Message.conversation_id)
                .where(
                    Conversation.organization_id == DEMO_ORG_ID, Message.role == MessageRole.USER
                )
            )
        )
        newest_document = await session.scalar(
            select(func.max(Document.created_at)).where(Document.organization_id == DEMO_ORG_ID)
        )
        rewrites = await count(
            session,
            UsageEvent,
            UsageEvent.organization_id == DEMO_ORG_ID,
            UsageEvent.event_type == UsageEventType.QUERY_REWRITE,
        )
        conversations = await count(
            session,
            Conversation,
            Conversation.organization_id == DEMO_ORG_ID,
        )
        newest_usage = await session.scalar(
            select(func.max(UsageEvent.created_at)).where(UsageEvent.organization_id == DEMO_ORG_ID)
        )
    assert min(times) >= NOW - timedelta(days=90)
    assert max(times) <= NOW
    assert newest_usage is not None
    assert newest_usage <= NOW
    assert newest_document is not None
    assert newest_document <= NOW
    # Only follow-up questions are rewritten: every question but a conversation's first.
    assert rewrites == len(times) - conversations > 0
    first_month = sum(1 for t in times if t < NOW - timedelta(days=60))
    last_month = sum(1 for t in times if t >= NOW - timedelta(days=30))
    assert last_month > first_month


async def test_a_second_run_changes_nothing(
    session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    await seed(session_factory, test_settings, email=EMAIL, password=PASSWORD, now=NOW)
    before = await seeded_counts(session_factory)

    again = await seed(session_factory, test_settings, email=EMAIL, password=None, now=NOW)

    assert not again.created
    assert await seeded_counts(session_factory) == before


async def test_refresh_recreates_only_the_demo_and_the_same_day_gives_the_same_data(
    session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    async with session_factory() as session:
        other_owner = User(email="other@example.com", password_hash="x", full_name="Other")
        session.add(other_owner)
        await session.flush()
        other = await OrganizationService(session).add_with_owner("Other org", owner=other_owner)
        session.add(KnowledgeBase(organization_id=other.id, name="Theirs", embedding_profile="p"))
        await session.commit()
        other_id = other.id
    first = await seed(session_factory, test_settings, email=EMAIL, password=PASSWORD, now=NOW)
    before = await seeded_counts(session_factory)

    again = await seed(
        session_factory, test_settings, email=EMAIL, password=None, refresh=True, now=NOW
    )

    assert again.created
    assert again.replaced
    assert (again.documents, again.questions, again.usage_events) == (
        first.documents,
        first.questions,
        first.usage_events,
    )
    assert await seeded_counts(session_factory) == before
    async with session_factory() as session:
        assert await session.get(Organization, other_id) is not None
        assert await count(session, KnowledgeBase, KnowledgeBase.organization_id == other_id) == 1
        assert await count(session, User, User.email == EMAIL) == 1


async def test_the_demo_account_is_its_owner_and_an_existing_account_keeps_its_password(
    session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    async with session_factory() as session:
        session.add(User(email=EMAIL, password_hash="kept-as-it-is", full_name="Someone"))
        await session.commit()

    result = await seed(session_factory, test_settings, email=EMAIL, password="ignored", now=NOW)

    assert result.created
    async with session_factory() as session:
        user = await session.scalar(select(User).where(User.email == EMAIL))
        assert user is not None
        assert user.password_hash == "kept-as-it-is"
        role = await session.scalar(
            select(OrganizationMembership.role).where(
                OrganizationMembership.organization_id == DEMO_ORG_ID,
                OrganizationMembership.user_id == user.id,
            )
        )
    assert role is OrgRole.OWNER


async def test_documents_are_never_picked_up_for_reprocessing(
    session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    """They have no file and no vectors: their profile keeps the index check away."""
    await seed(session_factory, test_settings, email=EMAIL, password=PASSWORD, now=NOW)

    async with session_factory() as session:
        profiles = set(
            await session.scalars(
                select(Document.embedding_profile).where(Document.organization_id == DEMO_ORG_ID)
            )
        )
        statuses = set(
            await session.scalars(
                select(Document.status).where(Document.organization_id == DEMO_ORG_ID)
            )
        )
    assert profiles == {DEMO_PROFILE}
    assert statuses <= {DocumentStatus.READY, DocumentStatus.FAILED}


@pytest.mark.parametrize(
    ("password", "reason"),
    [
        pytest.param(None, "DEMO_ACCOUNT_PASSWORD", id="no-password-for-a-new-account"),
        pytest.param("short", None, id="password-breaking-the-rules"),
    ],
)
async def test_a_new_account_needs_a_valid_password(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    password: str | None,
    reason: str | None,
) -> None:
    with pytest.raises(Exception) as raised:  # noqa: PT011 (two different errors)
        await seed(session_factory, test_settings, email=EMAIL, password=password, now=NOW)

    if reason:
        assert isinstance(raised.value, SeedRefusedError)
        assert reason in str(raised.value)
    assert password is None or password not in str(raised.value)
    assert (await seeded_counts(session_factory))["kbs"] == 0


async def test_production_is_refused(
    session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    production = test_settings.model_copy(update={"environment": Environment.PRODUCTION})

    with pytest.raises(SeedRefusedError, match="production"):
        await seed(session_factory, production, email=EMAIL, password=PASSWORD, now=NOW)


async def test_an_organization_already_using_the_address_is_left_alone(
    session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    async with session_factory() as session:
        session.add(Organization(name="Mine", slug=seed_demo.DEMO_SLUG))
        await session.commit()

    with pytest.raises(SeedRefusedError, match="cortex-demo"):
        await seed(session_factory, test_settings, email=EMAIL, password=PASSWORD, now=NOW)

    assert (await seeded_counts(session_factory))["kbs"] == 0
