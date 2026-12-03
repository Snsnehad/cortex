"""Conversations API (TASK-11.01): create, list, read, rename, delete, private to their
creator. Cross-tenant probes are in the isolation registry (tests/integration/tenancy.py);
this file covers privacy *inside* an organization and the data rules."""

import uuid
from typing import Any
from urllib.parse import urlencode

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import (
    Conversation,
    Message,
    MessageCitation,
    MessageRole,
    OrgRole,
    UsageEvent,
    UsageEventType,
)
from app.services.conversations import DEFAULT_TITLE
from tests.integration.api_helpers import Api, team
from tests.integration.db_helpers import add_all_and_commit
from tests.integration.factories import add_member, create_kb

pytestmark = pytest.mark.anyio

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def world(session_factory: Factory) -> dict[str, Any]:
    t = await team(session_factory)
    t["kb"] = await create_kb(session_factory, t["org"], name="Handbook")
    t["kb2"] = await create_kb(session_factory, t["org"], name="Policies")
    return t


def base(world: dict[str, Any]) -> str:
    return f"/orgs/{world['org'].id}/conversations"


async def create(api: Api, user: Any, world: dict[str, Any], **body: Any) -> Any:
    payload = {"knowledge_base_id": str(world["kb"].id), **body}
    return await api(user, "POST", base(world), json=payload)


async def listing(api: Api, user: Any, world: dict[str, Any], **params: Any) -> Any:
    query = urlencode({k: v for k, v in params.items() if v is not None})
    return await api(user, "GET", f"{base(world)}?{query}" if query else base(world))


def code(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


def without_request_id(response: Any) -> dict[str, Any]:
    error: dict[str, Any] = dict(response.json()["error"])
    error.pop("request_id", None)
    return error


# --- create ---------------------------------------------------------------------------------


async def test_any_member_creates_a_conversation_in_a_knowledge_base(
    api: Api, world: dict[str, Any]
) -> None:
    response = await create(api, world["member"], world, title="  Leave questions  ")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["title"] == "Leave questions"
    assert body["knowledge_base_id"] == str(world["kb"].id)
    assert set(body) == {"id", "knowledge_base_id", "title", "created_at", "updated_at"}
    assert body["created_at"] == body["updated_at"]


async def test_without_a_title_it_gets_the_default_one(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    body = (await create(api, world["owner"], world)).json()
    assert body["title"] == DEFAULT_TITLE == "New conversation"
    async with session_factory() as session:
        stored = await session.get(Conversation, uuid.UUID(body["id"]))
    assert stored is not None
    assert (stored.user_id, stored.organization_id) == (world["owner"].id, world["org"].id)


async def test_an_unknown_deleted_or_foreign_knowledge_base_is_not_found(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    other = await team(session_factory)
    foreign_kb = await create_kb(session_factory, other["org"], name="Theirs")
    assert (
        await api(
            world["owner"], "DELETE", f"/orgs/{world['org'].id}/knowledge-bases/{world['kb2'].id}"
        )
    ).status_code == 202

    responses = [
        await create(api, world["member"], world, knowledge_base_id=str(uuid.uuid4())),
        await create(api, world["member"], world, knowledge_base_id=str(foreign_kb.id)),
        await create(api, world["member"], world, knowledge_base_id=str(world["kb2"].id)),
    ]

    assert [code(r) for r in responses] == [(404, "KNOWLEDGE_BASE_NOT_FOUND")] * 3
    assert len({str(without_request_id(r)) for r in responses}) == 1  # indistinguishable


@pytest.mark.parametrize(
    "body",
    [
        {"title": ""},
        {"title": "   "},
        {"title": "x" * 201},
        {"knowledge_base_id": "not-a-uuid"},
        {"surprise": True},
    ],
)
async def test_invalid_creates_are_refused(
    api: Api, world: dict[str, Any], body: dict[str, Any]
) -> None:
    assert code(await create(api, world["member"], world, **body)) == (422, "VALIDATION_ERROR")


async def test_outsiders_and_anonymous_callers_are_refused(api: Api, world: dict[str, Any]) -> None:
    assert (await create(api, None, world)).status_code == 401
    assert code(await create(api, world["outsider"], world))[0] in (403, 404)


# --- privacy inside the organization --------------------------------------------------------


async def test_a_conversation_is_invisible_to_every_other_member(
    api: Api, world: dict[str, Any]
) -> None:
    """The owner and an admin of the same organization see a member's conversation exactly
    as they see an id that does not exist."""
    mine = (await create(api, world["member"], world, title="Private")).json()
    path = f"{base(world)}/{mine['id']}"
    missing = f"{base(world)}/{uuid.uuid4()}"

    for intruder in (world["owner"], world["admin"]):
        for method, json in (("GET", None), ("PATCH", {"title": "Mine now"}), ("DELETE", None)):
            theirs = await api(intruder, method, path, json=json)
            nothing = await api(intruder, method, missing, json=json)
            assert code(theirs) == (404, "CONVERSATION_NOT_FOUND"), (intruder, method)
            assert without_request_id(theirs) == without_request_id(nothing)
        listed = (await listing(api, intruder, world)).json()["items"]
        assert mine["id"] not in [c["id"] for c in listed]

    still = await api(world["member"], "GET", path)
    assert (still.status_code, still.json()["title"]) == (200, "Private")


# --- list -----------------------------------------------------------------------------------


async def test_the_list_shows_my_conversations_most_recently_active_first(
    api: Api, world: dict[str, Any]
) -> None:
    first = (await create(api, world["member"], world, title="First")).json()
    second = (await create(api, world["member"], world, title="Second")).json()
    await create(api, world["admin"], world, title="Someone else's")
    # Renaming the first makes it the most recently active.
    renamed = await api(
        world["member"], "PATCH", f"{base(world)}/{first['id']}", json={"title": "First, renamed"}
    )
    assert renamed.status_code == 200

    items = (await listing(api, world["member"], world)).json()["items"]

    assert [c["title"] for c in items] == ["First, renamed", "Second"]
    assert renamed.json()["updated_at"] > second["updated_at"]


async def test_the_list_can_be_limited_to_one_knowledge_base(
    api: Api, world: dict[str, Any]
) -> None:
    await create(api, world["member"], world, title="Handbook thread")
    await create(
        api, world["member"], world, title="Policy thread", knowledge_base_id=str(world["kb2"].id)
    )

    only_kb2 = (
        await listing(api, world["member"], world, knowledge_base_id=world["kb2"].id)
    ).json()
    unknown = (await listing(api, world["member"], world, knowledge_base_id=uuid.uuid4())).json()

    assert [c["title"] for c in only_kb2["items"]] == ["Policy thread"]
    assert unknown["items"] == []


async def test_pages_follow_each_other_and_a_cursor_is_bound_to_its_list(
    api: Api, world: dict[str, Any]
) -> None:
    created = [(await create(api, world["member"], world, title=f"T{i}")).json() for i in range(5)]

    seen: list[str] = []
    cursor = None
    while True:
        page = (await listing(api, world["member"], world, limit=2, cursor=cursor)).json()
        seen += [c["id"] for c in page["items"]]
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break
    first_page = (await listing(api, world["member"], world, limit=2)).json()
    cursor = first_page["next_cursor"]

    assert seen == [c["id"] for c in reversed(created)]  # newest first, none twice or lost
    assert code(
        await listing(
            api, world["member"], world, limit=2, cursor=cursor, knowledge_base_id=world["kb"].id
        )
    ) == (400, "INVALID_CURSOR")
    assert code(await listing(api, world["admin"], world, limit=2, cursor=cursor)) == (
        400,
        "INVALID_CURSOR",
    )


# --- rename and delete ----------------------------------------------------------------------


async def test_renaming_changes_only_the_title(api: Api, world: dict[str, Any]) -> None:
    mine = (await create(api, world["member"], world, title="Old")).json()

    response = await api(
        world["member"], "PATCH", f"{base(world)}/{mine['id']}", json={"title": " New "}
    )

    body = response.json()
    assert (response.status_code, body["title"]) == (200, "New")
    assert (body["id"], body["knowledge_base_id"], body["created_at"]) == (
        mine["id"],
        mine["knowledge_base_id"],
        mine["created_at"],
    )


@pytest.mark.parametrize(
    "body",
    [{}, {"title": ""}, {"title": None}, {"knowledge_base_id": str(uuid.uuid4()), "title": "x"}],
)
async def test_invalid_renames_are_refused(
    api: Api, world: dict[str, Any], body: dict[str, Any]
) -> None:
    mine = (await create(api, world["member"], world)).json()
    response = await api(world["member"], "PATCH", f"{base(world)}/{mine['id']}", json=body)
    assert code(response) == (422, "VALIDATION_ERROR")


async def test_deleting_removes_messages_and_citations_but_keeps_usage_history(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    mine = (await create(api, world["member"], world)).json()
    conversation_id = uuid.UUID(mine["id"])
    question = Message(conversation_id=conversation_id, role=MessageRole.USER, content="Leave?")
    answer = Message(conversation_id=conversation_id, role=MessageRole.ASSISTANT, content="25 [S1]")
    await add_all_and_commit(session_factory, question, answer)
    citation = MessageCitation(
        message_id=answer.id, marker=1, document_filename="handbook.pdf", snippet="25 days"
    )
    usage = UsageEvent(
        organization_id=world["org"].id,
        user_id=world["member"].id,
        event_type=UsageEventType.LLM_COMPLETION,
        provider="fake",
        model="fake-llm",
        message_id=answer.id,
    )
    await add_all_and_commit(session_factory, citation, usage)

    response = await api(world["member"], "DELETE", f"{base(world)}/{mine['id']}")

    assert (response.status_code, response.content) == (204, b"")
    assert (await api(world["member"], "GET", f"{base(world)}/{mine['id']}")).status_code == 404
    async with session_factory() as session:
        counts = [
            await session.scalar(select(func.count()).select_from(model).where(condition))
            for model, condition in (
                (Conversation, Conversation.id == conversation_id),
                (Message, Message.conversation_id == conversation_id),
                (MessageCitation, MessageCitation.message_id == answer.id),
                (UsageEvent, UsageEvent.message_id == answer.id),
            )
        ]
    assert counts == [0, 0, 0, 1]  # usage history survives (no foreign key)


async def test_conversations_of_a_deleted_knowledge_base_disappear(
    api: Api, world: dict[str, Any]
) -> None:
    mine = (await create(api, world["member"], world)).json()
    kb_path = f"/orgs/{world['org'].id}/knowledge-bases/{world['kb'].id}"
    assert (await api(world["owner"], "DELETE", kb_path)).status_code == 202

    assert code(await api(world["member"], "GET", f"{base(world)}/{mine['id']}")) == (
        404,
        "CONVERSATION_NOT_FOUND",
    )
    assert (await listing(api, world["member"], world)).json()["items"] == []


async def test_my_conversations_in_another_organization_stay_there(
    api: Api, world: dict[str, Any], session_factory: Factory
) -> None:
    """A user in two organizations: each organization's routes show only its own
    conversations, even to their common creator."""
    other = await team(session_factory)
    await add_member(session_factory, other["org"], world["member"], OrgRole.MEMBER)
    other_kb = await create_kb(session_factory, other["org"], name="Elsewhere")
    elsewhere = (
        await api(
            world["member"],
            "POST",
            f"/orgs/{other['org'].id}/conversations",
            json={"knowledge_base_id": str(other_kb.id), "title": "In the other org"},
        )
    ).json()
    here = (await create(api, world["member"], world, title="Here")).json()

    via_this_org = await api(world["member"], "GET", f"{base(world)}/{elsewhere['id']}")
    listed_here = (await listing(api, world["member"], world)).json()["items"]

    assert code(via_this_org) == (404, "CONVERSATION_NOT_FOUND")
    assert [c["id"] for c in listed_here] == [here["id"]]
