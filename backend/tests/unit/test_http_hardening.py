"""Security headers, CORS, trusted hosts, body limit and API docs (TASK-15.03).

The whole app is built, without a database: every request here is answered before one is used.
"""

import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from pydantic import BaseModel
from starlette.routing import Match

from app.config import Settings
from app.main import UPLOAD_PATH, create_app
from tests.unit.test_settings import safe_production_overrides

pytestmark = pytest.mark.anyio

LIVE = "/api/v1/health/live"
LOGIN = "/api/v1/auth/login"
DOCS = "/api/v1/docs"
OPENAPI = "/api/v1/openapi.json"
UPLOAD = "/api/v1/orgs/o/knowledge-bases/k/documents"
PARTNER = "https://partner.example.com"
KIB = 1024


class _Echo(BaseModel):
    text: str


def build(**overrides: Any) -> FastAPI:
    app = create_app(Settings(_env_file=None, **overrides))

    @app.get("/api/v1/_test/boom")
    async def boom() -> None:
        raise RuntimeError("kaboom")

    @app.post("/api/v1/_test/echo")
    async def echo(body: _Echo) -> int:
        return len(body.text)

    @app.post("/api/v1/_test/stream")
    async def stream(request: Request) -> int:
        return sum([len(chunk) async for chunk in request.stream()])

    return app


def client_for(app: FastAPI, host: str = "app.example.com") -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"https://{host}")


@pytest.fixture
async def dev() -> AsyncIterator[httpx.AsyncClient]:
    async with client_for(build(cors_origins=[PARTNER])) as client:
        yield client


@pytest.fixture
async def production(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    # The S3 client looks for credentials when it is built: never the developer's own.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("AWS_CONFIG_FILE", "none")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    async with client_for(build(**safe_production_overrides(cors_origins=[]))) as client:
        yield client


# --- headers ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", LIVE, 200),
        ("GET", "/api/v1/nowhere", 404),
        ("PUT", LOGIN, 405),
        ("GET", "/api/v1/auth/me", 401),
        ("GET", "/api/v1/_test/boom", 500),
    ],
)
async def test_every_answer_carries_the_security_headers(
    production: httpx.AsyncClient, method: str, path: str, status: int
) -> None:
    response = await production.request(method, path)

    assert response.status_code == status
    headers = response.headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["cross-origin-resource-policy"] == "same-origin"
    assert headers["cache-control"] == "no-store"
    assert headers["strict-transport-security"] == "max-age=31536000"
    assert "default-src 'none'" in headers["content-security-policy"]
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert "unsafe" not in headers["content-security-policy"]
    assert "server" not in headers


async def test_http_is_not_forbidden_during_development(dev: httpx.AsyncClient) -> None:
    # HSTS on localhost would break every other project served there over http.
    assert "strict-transport-security" not in (await dev.get(LIVE)).headers


# --- API docs -----------------------------------------------------------------------------


async def test_api_docs_are_off_in_production(production: httpx.AsyncClient) -> None:
    for path in (DOCS, OPENAPI, f"{DOCS}/oauth2-redirect", "/docs", "/redoc", "/openapi.json"):
        assert (await production.get(path)).status_code == 404, path


async def test_api_docs_page_may_load_exactly_what_it_uses(dev: httpx.AsyncClient) -> None:
    page = await dev.get(DOCS)
    csp = page.headers["content-security-policy"]

    assert page.status_code == 200
    sources = re.findall(r'(?:src|href)="(https://[^/"]+)', page.text)
    assert sources
    assert all(source in csp for source in sources)
    assert "frame-ancestors 'none'" in csp
    assert "unsafe" not in (await dev.get(OPENAPI)).headers["content-security-policy"]


# --- CORS ---------------------------------------------------------------------------------


def preflight(origin: str, method: str = "POST", headers: str = "authorization") -> dict[str, str]:
    return {
        "Origin": origin,
        "Access-Control-Request-Method": method,
        "Access-Control-Request-Headers": headers,
    }


async def test_a_listed_origin_may_call_the_api_with_the_cookie(dev: httpx.AsyncClient) -> None:
    allowed = await dev.options(
        LOGIN, headers=preflight(PARTNER, headers="authorization,content-type,x-requested-with")
    )
    answer = await dev.get(LIVE, headers={"Origin": PARTNER})

    assert allowed.status_code == 200
    for response in (allowed, answer):
        assert response.headers["access-control-allow-origin"] == PARTNER
        assert response.headers["access-control-allow-credentials"] == "true"
    assert "retry-after" in answer.headers["access-control-expose-headers"].lower()


async def test_a_listed_origin_can_read_error_answers(dev: httpx.AsyncClient) -> None:
    for path in ("/api/v1/_test/boom", "/api/v1/nowhere"):
        response = await dev.get(path, headers={"Origin": PARTNER})
        assert response.status_code in (404, 500)
        assert response.headers["access-control-allow-origin"] == PARTNER


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example",
        "http://partner.example.com",
        "https://partner.example.com.evil.example",
        "https://sub.partner.example.com",
        "https://partner.example.com:8443",
        "null",
    ],
)
async def test_other_origins_are_refused(dev: httpx.AsyncClient, origin: str) -> None:
    refused = await dev.options(LOGIN, headers=preflight(origin))
    answer = await dev.get(LIVE, headers={"Origin": origin})

    assert refused.status_code == 400
    for response in (refused, answer):
        assert "access-control-allow-origin" not in response.headers


async def test_methods_and_headers_the_api_does_not_use_are_refused(
    dev: httpx.AsyncClient,
) -> None:
    for asked in (preflight(PARTNER, method="PUT"), preflight(PARTNER, headers="x-other")):
        assert (await dev.options(LOGIN, headers=asked)).status_code == 400


async def test_without_origins_nobody_is_allowed(production: httpx.AsyncClient) -> None:
    refused = await production.options(LOGIN, headers=preflight("https://app.example.com"))

    assert refused.status_code == 400
    assert "access-control-allow-origin" not in refused.headers


# --- trusted hosts ------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["app.example.com", "APP.example.com", "app.example.com:8443"])
async def test_our_own_host_is_served(production: httpx.AsyncClient, host: str) -> None:
    response = await production.get("/api/v1/auth/me", headers={"Host": host})

    assert response.status_code == 401


@pytest.mark.parametrize(
    "host",
    ["evil.example", "app.example.com.evil.example", "xapp.example.com", "10.0.0.7:8000", ""],
)
async def test_a_foreign_host_is_refused(production: httpx.AsyncClient, host: str) -> None:
    # Without the check, the trailing slash answers 307 to http://<that host>/…
    response = await production.get(f"{LIVE}/", headers={"Host": host})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_HOST"
    assert response.json()["error"]["request_id"] == response.headers["x-request-id"]
    assert "location" not in response.headers


async def test_probes_and_scrapes_reach_the_container_by_ip(production: httpx.AsyncClient) -> None:
    by_ip = {"Host": "10.0.0.7:8000"}

    assert (await production.get(LIVE, headers=by_ip)).status_code == 200
    assert (await production.get("/metrics", headers=by_ip)).status_code == 401  # its own token


# --- body limit ---------------------------------------------------------------------------


async def test_a_declared_body_over_the_limit_is_refused(dev: httpx.AsyncClient) -> None:
    response = await dev.post(LOGIN, content=b" " * (256 * KIB + 1))

    assert response.status_code == 413
    error = response.json()["error"]
    assert (error["code"], error["details"]) == ("PAYLOAD_TOO_LARGE", {"max_bytes": 256 * KIB})


async def test_a_body_of_exactly_the_limit_is_read(dev: httpx.AsyncClient) -> None:
    text = "x" * (256 * KIB - len('{"text":""}'))

    response = await dev.post(
        "/api/v1/_test/echo",
        content=f'{{"text":"{text}"}}',
        headers={"Content-Type": "application/json"},
    )

    assert (response.status_code, response.json()) == (200, len(text))


@pytest.mark.parametrize("path", [LOGIN, "/api/v1/_test/stream"])
async def test_a_body_without_a_length_is_cut_off_as_it_arrives(
    dev: httpx.AsyncClient, path: str
) -> None:
    sent = 0

    async def endless() -> AsyncIterator[bytes]:
        nonlocal sent
        for _ in range(1000):
            sent += 64 * KIB
            yield b" " * 64 * KIB

    response = await dev.post(path, content=endless())

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert sent == 5 * 64 * KIB  # one chunk over the limit, and no more


async def test_uploads_have_their_own_limit(dev: httpx.AsyncClient) -> None:
    # 401: it passed the limit and reached the route's own checks.
    response = await dev.post(UPLOAD, content=b" " * (300 * KIB))
    assert response.status_code == 401

    # Only POST on exactly that path.
    for method, path in (("PATCH", UPLOAD), ("POST", f"{UPLOAD}/x"), ("POST", f"/x{UPLOAD}")):
        response = await dev.request(method, path, content=b" " * (300 * KIB))
        assert response.status_code == 413, (method, path)


def test_the_upload_exemption_matches_one_route() -> None:
    app = create_app(Settings(_env_file=None))
    paths = app.openapi()["paths"]
    exempt = [
        path
        for path, operations in paths.items()
        if "post" in operations and UPLOAD_PATH.fullmatch(path)
    ]

    assert exempt == ["/api/v1/orgs/{org_id}/knowledge-bases/{kb_id}/documents"]
    scope = {"type": "http", "method": "POST", "path": UPLOAD, "headers": []}
    assert any(route.matches(scope)[0] is not Match.NONE for route in app.routes)
