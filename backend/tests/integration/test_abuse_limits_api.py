"""Limits and input checks added by the OWASP API review (TASK-15.01), end to end."""

import json
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from tests.integration.api_helpers import Api, Factory, code, team
from tests.integration.factories import create_document, create_kb, create_user
from tests.integration.test_rate_limit import DEAD_REDIS_URL

pytestmark = pytest.mark.anyio

LIMITED = (429, "RATE_LIMITED")
NEW_PASSWORD = "correct horse battery staple"


@pytest.fixture
def test_settings(test_settings: Settings, request: pytest.FixtureRequest) -> Settings:
    """The app of this module: two of everything per hour; Redis down where asked."""
    limits = {
        "password_change_per_user_per_hour": 2,
        "member_add_per_user_per_hour": 2,
        "org_create_per_user_per_hour": 2,
        "upload_per_user_per_hour": 2,
    }
    changes: dict[str, Any] = {
        "rate_limit": test_settings.rate_limit.model_copy(update=limits),
    }
    if getattr(request, "param", None) == "redis-down":
        changes["redis"] = test_settings.redis.model_copy(update={"url": DEAD_REDIS_URL})
    return test_settings.model_copy(update=changes)


redis_down = pytest.mark.parametrize("test_settings", ["redis-down"], indirect=True)


def password_change(guess: str) -> dict[str, str]:
    return {"current_password": guess, "new_password": NEW_PASSWORD}


async def test_guessing_the_current_password_is_limited_per_user(
    api: Api, session_factory: Factory
) -> None:
    victim, other = await create_user(session_factory), await create_user(session_factory)

    async def guess(user: Any, n: int) -> tuple[int, str | None]:
        body = password_change(f"wrong guess {n}")
        return code(await api(user, "POST", "/auth/me/password", body))

    assert [await guess(victim, n) for n in range(3)] == [
        (422, "INVALID_CURRENT_PASSWORD"),
        (422, "INVALID_CURRENT_PASSWORD"),
        LIMITED,
    ]
    assert await guess(other, 0) == (422, "INVALID_CURRENT_PASSWORD")


async def test_testing_emails_is_limited_per_user_across_their_organizations(
    api: Api, session_factory: Factory
) -> None:
    prober = await create_user(session_factory)
    orgs = [(await api(prober, "POST", "/orgs", {"name": f"O{i}"})).json()["id"] for i in range(2)]

    async def probe(org: str, n: int) -> tuple[int, str | None]:
        body = {"email": f"person{n}@example.com"}
        return code(await api(prober, "POST", f"/orgs/{org}/members", body))

    assert await probe(orgs[0], 1) == (404, "USER_NOT_FOUND")
    assert await probe(orgs[0], 2) == (404, "USER_NOT_FOUND")
    assert await probe(orgs[1], 3) == LIMITED  # another organization brings no new attempts


async def test_creating_organizations_is_limited_per_user(
    api: Api, session_factory: Factory
) -> None:
    user, other = await create_user(session_factory), await create_user(session_factory)

    created = [code(await api(user, "POST", "/orgs", {"name": "Org"})) for _ in range(3)]

    assert created == [(201, None), (201, None), LIMITED]
    assert (await api(other, "POST", "/orgs", {"name": "Org"})).status_code == 201


async def test_reprocessing_counts_towards_the_upload_quota(
    api: Api, api_app: FastAPI, api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    t = await team(session_factory)
    kb = await create_kb(session_factory, t["org"])
    docs = [await create_document(session_factory, kb) for _ in range(3)]
    base = f"/orgs/{t['org'].id}"

    answers = [
        code(await api(t["member"], "POST", f"{base}/documents/{d.id}/reprocess")) for d in docs
    ]
    token = api_app.state.access_tokens.issue(t["member"].id).token
    upload = await api_client.post(
        f"/api/v1{base}/knowledge-bases/{kb.id}/documents",
        files={"file": ("a.md", b"# Hello")},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert answers == [(202, None), (202, None), LIMITED]
    assert code(upload) == LIMITED
    again = await api(t["admin"], "POST", f"{base}/documents/{docs[2].id}/reprocess")
    assert again.status_code == 202  # the refused request started nothing


@redis_down
async def test_security_limits_fail_closed_and_the_quota_fails_open(
    api: Api, session_factory: Factory
) -> None:
    t = await team(session_factory)
    kb = await create_kb(session_factory, t["org"])
    doc = await create_document(session_factory, kb)
    base = f"/orgs/{t['org'].id}"
    owner = t["owner"]
    closed = (503, "RATE_LIMIT_UNAVAILABLE")

    changed = await api(owner, "POST", "/auth/me/password", password_change("guess"))
    added = await api(owner, "POST", f"{base}/members", {"email": "x@example.com"})
    created = await api(owner, "POST", "/orgs", {"name": "Org"})
    reprocessed = await api(owner, "POST", f"{base}/documents/{doc.id}/reprocess")

    assert [code(changed), code(added), code(created)] == [closed, closed, closed]
    assert reprocessed.status_code == 202


async def test_a_nul_character_is_a_validation_error_not_a_crash(
    api: Api, api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    t = await team(session_factory)
    owner, org = t["owner"], f"/orgs/{t['org'].id}"
    kb = await create_kb(session_factory, t["org"])
    kb_path = f"{org}/knowledge-bases/{kb.id}"
    chat = {"knowledge_base_id": str(kb.id)}
    cid = (await api(owner, "POST", f"{org}/conversations", chat)).json()["id"]
    bad = "a\x00b"
    account = {"email": "new@example.com", "password": NEW_PASSWORD, "full_name": "New"}

    requests: list[tuple[str, str, dict[str, Any], str]] = [
        ("POST", "/auth/register", {**account, "full_name": bad}, "full_name"),
        ("POST", "/auth/register", {**account, "organization_name": bad}, "organization_name"),
        ("POST", "/auth/login", {"email": bad, "password": "x"}, "email"),
        ("PATCH", "/auth/me", {"full_name": bad}, "full_name"),
        ("POST", "/orgs", {"name": bad}, "name"),
        ("PATCH", org, {"name": bad}, "name"),
        ("POST", f"{org}/knowledge-bases", {"name": bad}, "name"),
        ("PATCH", kb_path, {"description": bad}, "description"),
        ("POST", f"{org}/conversations", {**chat, "title": bad}, "title"),
        ("PATCH", f"{org}/conversations/{cid}", {"title": bad}, "title"),
        ("POST", f"{org}/conversations/{cid}/messages", {"content": bad}, "content"),
        ("POST", f"{org}/search", {"query": bad}, "query"),
    ]
    for method, path, body, field in requests:
        response = await api(owner, method, path, body)
        assert code(response) == (422, "VALIDATION_ERROR"), (method, path, response.text)
        (error,) = response.json()["error"]["details"]["fields"]
        assert (error["loc"], error["type"]) == (["body", field], "nul_character")
        assert "\\u0000" not in json.dumps(error)

    search = await api(owner, "GET", f"{kb_path}/documents?q=a%00b")
    cursor = await api(owner, "GET", f"{kb_path}/documents?cursor=a%00b")
    assert code(search) == (422, "VALIDATION_ERROR")
    assert code(cursor) == (400, "INVALID_CURSOR")
