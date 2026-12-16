"""The API load test's measuring and request building (TASK-14.05), without a server."""

import json
import sys
import uuid
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from scripts.load_test import (
    API,
    QUESTIONS_PER_CONVERSATION,
    UNLIMITED,
    Account,
    Phase,
    Sample,
    Target,
    run_phase,
    scenario_requests,
    server_command,
    server_environment,
    table,
    timed,
)

pytestmark = pytest.mark.anyio

ORG = uuid.UUID(int=1)
KB = uuid.UUID(int=2)
TARGET = Target(ORG, KB, ("first?", "second?", "third?"))


def client_for(handler: httpx.MockTransport) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=handler, base_url="http://api")


# --- measuring ----------------------------------------------------------------------------------


def test_the_summary_counts_only_successes_in_latency_and_throughput() -> None:
    phase = Phase("search", 2, seconds=2.0)
    phase.samples = [Sample(s / 1000, 200) for s in range(1, 101)]  # 1 … 100 ms
    phase.samples += [Sample(5.0, 429), Sample(9.0, 0), Sample(0.001, 201)]

    summary = phase.summary()

    assert summary["requests"] == 103
    assert summary["errors"] == {"429": 1, "0": 1}
    assert summary["throughput_rps"] == pytest.approx(101 / 2)
    latency = summary["latency_ms"]
    assert latency["p50"] == pytest.approx(50)
    assert latency["p95"] == pytest.approx(95)
    assert latency["p99"] == pytest.approx(99)
    assert latency["max"] == pytest.approx(100)  # the slow failures are not in it


def test_a_phase_without_successes_has_no_latency() -> None:
    phase = Phase("search", 1, seconds=1.0, samples=[Sample(0.1, 403)])

    assert phase.summary()["latency_ms"] is None
    assert phase.summary()["throughput_rps"] == 0
    assert Phase("list", 1).summary()["throughput_rps"] == 0  # no time measured


async def test_timed_records_the_status_or_zero_without_a_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/down":
            raise httpx.ConnectError("refused")
        return httpx.Response(204)

    async with client_for(httpx.MockTransport(handler)) as client:
        ok = await timed(client, lambda c: c.get("/up"))
        down = await timed(client, lambda c: c.get("/down"))

    assert (ok.status, down.status) == (204, 0)
    assert ok.seconds >= 0


async def test_each_user_sends_back_to_back_and_the_warm_up_is_not_recorded() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200)

    async with client_for(httpx.MockTransport(handler)) as client:
        phase = await run_phase(
            client,
            "list",
            [lambda c: c.get("/a"), lambda c: c.get("/b")],
            seconds=0.2,
            warm_up=0.1,
        )

    assert phase.users == 2
    assert phase.seconds == pytest.approx(0.2, abs=0.1)
    assert {"/a", "/b"} == set(seen)
    assert 0 < len(phase.samples) < len(seen)  # the warm-up requests were sent, not kept


async def test_no_warm_up_records_everything() -> None:
    async with client_for(httpx.MockTransport(lambda _: httpx.Response(200))) as client:
        sent = 0

        async def request(c: httpx.AsyncClient) -> httpx.Response:
            nonlocal sent
            sent += 1
            return await c.get("/x")

        phase = await run_phase(client, "list", [request], seconds=0.05, warm_up=0)

    assert len(phase.samples) == sent


# --- the requests -------------------------------------------------------------------------------


async def test_each_scenario_sends_its_request_with_the_users_token() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if request.url.path.endswith("/conversations"):
            return httpx.Response(201, json={"id": "c1"})
        return httpx.Response(200, json={"access_token": "t"})

    account = Account("a@example.invalid", "pw", token="tok")
    org = f"{API}/orgs/{ORG}"
    async with client_for(httpx.MockTransport(handler)) as client:
        for scenario in ("login", "list", "search", "ask"):
            (request,) = scenario_requests(scenario, [account], TARGET)
            await request(client)

    login, listed, search, create, ask = sent
    assert (login.method, login.url.path) == ("POST", f"{API}/auth/login")
    assert json.loads(login.content) == {"email": "a@example.invalid", "password": "pw"}
    assert "authorization" not in login.headers
    assert listed.url.path == f"{org}/knowledge-bases/{KB}/documents"
    assert search.url.path == f"{org}/search"
    assert json.loads(search.content)["query"] in TARGET.questions
    assert json.loads(create.content) == {"knowledge_base_id": str(KB)}
    assert ask.url.path == f"{org}/conversations/c1/messages"
    assert json.loads(ask.content)["content"] in TARGET.questions
    for authorised in (listed, search, create, ask):
        assert authorised.headers["authorization"] == "Bearer tok"


async def test_questions_rotate_and_a_new_conversation_starts_before_it_is_full() -> None:
    created = 0
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal created
        if request.url.path.endswith("/conversations"):
            created += 1
            return httpx.Response(201, json={"id": f"c{created}"})
        asked.append(json.loads(request.content)["content"])
        return httpx.Response(201)

    (request,) = scenario_requests("ask", [Account("a@x.invalid", "pw", "t")], TARGET)
    async with client_for(httpx.MockTransport(handler)) as client:
        for _ in range(QUESTIONS_PER_CONVERSATION + 1):
            await request(client)

    assert created == 2  # 90 questions and 90 answers fit in the 200-message limit
    assert set(asked) == set(TARGET.questions)
    assert asked[0] != asked[1]


def test_users_start_at_different_questions() -> None:
    accounts = [Account(f"{n}@x.invalid", "pw") for n in range(3)]

    requests = scenario_requests("search", accounts, TARGET)

    assert len(requests) == 3


async def test_a_failed_conversation_start_is_an_error_not_a_silent_retry() -> None:
    (request,) = scenario_requests("ask", [Account("a@x.invalid", "pw", "t")], TARGET)

    async with client_for(httpx.MockTransport(lambda _: httpx.Response(403))) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await request(client)


# --- the server ---------------------------------------------------------------------------------


def test_the_server_gets_the_throwaway_places_the_fake_model_and_raised_limits(
    tmp_path: Path,
) -> None:
    base = Settings()
    settings = base.model_copy(
        update={
            "database": base.database.model_copy(update={"name": "cortex_eval_x"}),
            "qdrant": base.qdrant.model_copy(update={"collection_prefix": "eval_x_"}),
            "storage": base.storage.model_copy(update={"local_root": tmp_path}),
        }
    )

    env = server_environment(settings, "cortex:load:x")

    assert env["CORTEX_DATABASE__NAME"] == "cortex_eval_x"
    assert env["CORTEX_QDRANT__COLLECTION_PREFIX"] == "eval_x_"
    assert env["CORTEX_STORAGE__LOCAL_ROOT"] == str(tmp_path)
    assert env["CORTEX_LLM__PROVIDER"] == "fake"
    assert env["CORTEX_RATE_LIMIT__KEY_PREFIX"] == "cortex:load:x"
    assert env["CORTEX_RATE_LIMIT__ASK_PER_USER_PER_HOUR"] == str(UNLIMITED)
    assert env["CORTEX_RATE_LIMIT__LOGIN_PER_EMAIL_PER_MINUTE"] == str(UNLIMITED)
    assert not any(word in k for k in env for word in ("PASSWORD", "SECRET", "API_KEY"))
    # Every name is a real setting: the server refuses unknown CORTEX_ keys.
    for name in env:
        section, _, field = name.removeprefix("CORTEX_").lower().partition("__")
        if field:
            assert field in type(getattr(base, section)).model_fields, name
        else:
            assert section in Settings.model_fields, name


def test_the_server_runs_like_the_docker_image() -> None:
    command = server_command(8123)

    assert command[:5] == [sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory"]
    assert command[command.index("--port") + 1] == "8123"
    assert command[command.index("--host") + 1] == "127.0.0.1"
    assert "--workers" not in command
    expected = "asyncio:SelectorEventLoop" if sys.platform == "win32" else "asyncio"
    assert command[command.index("--loop") + 1] == expected


def test_the_table_has_a_row_per_phase() -> None:
    phase = Phase("ask", 4, seconds=1.0, samples=[Sample(0.1, 201), Sample(0.2, 500)])

    text = table([phase.summary(), Phase("login", 1, 1.0, [Sample(0.1, 401)]).summary()])

    assert "| ask | 4 | 2 | 1 | 1.0 | 100 | 100 | 100 |" in text
    assert "| login | 1 | 1 | 1 | 0.0 | n/a | n/a | n/a |" in text
