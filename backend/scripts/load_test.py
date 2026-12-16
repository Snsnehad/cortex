"""API load test (TASK-14.05): latency percentiles and throughput of login, list, search, ask.

    uv run python -m scripts.load_test                         # 1, 4 and 8 users, 30 s each
    uv run python -m scripts.load_test --users 1 4 --seconds 10 --documents 2

Needs the Compose services and the built corpus (``scripts.eval_corpus``). Like the
evaluations it works in a throwaway place: a new migrated database, its own Qdrant prefix,
Redis rate-limit keys and upload folder, all removed afterwards.

1. The corpus (or its first ``--documents``) is indexed in process, as in
   ``scripts.eval_retrieval``; the models are then closed again to free memory.
2. One admin account per simulated user is created (search is an admin endpoint), with
   a random password that is kept in memory only (never printed or written).
3. The real API is started as a separate process (uvicorn, one worker, as in the Docker
   image) on a free local port, with the **fake language model** (answers cost nothing and
   take no time, so "ask" measures Cortex itself: retrieval, prompt, database) and with
   **rate limits raised** out of the way (the test measures speed, not the limits).
4. For each scenario and each number of users, that many simulated users send requests
   back to back for ``--seconds`` (after a short warm-up), each with its own account.

Per scenario and user count: requests, errors by status, throughput (successful requests
per second) and the latency p50/p95/p99 seen by the client. The client runs on the same
machine as the server and every service: the numbers are for this machine, not a server.
Results go to ``eval/runs/load-<time>.json`` and the table to stdout.
"""

import argparse
import asyncio
import json
import os
import secrets
import socket
import statistics
import subprocess
import sys
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import redis.asyncio as redis

from app.config import Settings
from app.core.passwords import PasswordHasher
from app.core.tenancy import OrgContext
from app.database.session import create_engine, create_session_factory
from app.models import OrgRole, User
from app.rag.evaluation.questions import load_questions
from app.rag.evaluation.retrieval import percentile
from app.rag.index.services import IndexingServices
from app.services.organizations import OrganizationService
from app.storage.local import LocalStorage
from scripts.eval_questions import QUESTIONS
from scripts.eval_retrieval import (
    BACKEND,
    RUNS,
    Indexed,
    drop_collections,
    eval_settings,
    index_corpus,
    load_files,
    run_isolated,
)

API = "/api/v1"
UNLIMITED = 1_000_000  # rate limits for the server under test
WARM_UP_SECONDS = 3.0
SCENARIOS = ("login", "list", "search", "ask")
# A conversation holds at most chat.max_messages_per_conversation messages (200 by
# default, a question and its answer each): a simulated user starts a new one before that.
QUESTIONS_PER_CONVERSATION = 90


# --- measuring ----------------------------------------------------------------------------------


@dataclass(slots=True)
class Sample:
    seconds: float
    status: int  # 0: no response (connection error, timeout)


@dataclass(slots=True)
class Phase:
    scenario: str
    users: int
    seconds: float = 0.0
    samples: list[Sample] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        ok = [s.seconds * 1000 for s in self.samples if 200 <= s.status < 300]
        errors = Counter(str(s.status) for s in self.samples if not 200 <= s.status < 300)
        return {
            "scenario": self.scenario,
            "users": self.users,
            "seconds": round(self.seconds, 1),
            "requests": len(self.samples),
            "errors": dict(errors),
            "throughput_rps": len(ok) / self.seconds if self.seconds else 0.0,
            "latency_ms": (
                {
                    "p50": percentile(ok, 50),
                    "p95": percentile(ok, 95),
                    "p99": percentile(ok, 99),
                    "mean": statistics.fmean(ok),
                    "max": max(ok),
                }
                if ok
                else None
            ),
        }


Request = Callable[[httpx.AsyncClient], Awaitable[httpx.Response]]


async def timed(client: httpx.AsyncClient, request: Request) -> Sample:
    started = time.perf_counter()
    try:
        response = await request(client)
        status = response.status_code
    except httpx.HTTPError:
        status = 0
    return Sample(time.perf_counter() - started, status)


async def run_phase(
    client: httpx.AsyncClient,
    scenario: str,
    requests: Sequence[Request],
    seconds: float,
    warm_up: float = WARM_UP_SECONDS,
) -> Phase:
    """Each of ``requests`` (one per simulated user) is sent back to back by its own task:
    first for ``warm_up`` seconds (not recorded), then for ``seconds``."""
    phase = Phase(scenario, len(requests))
    recording = False
    stop_at = 0.0

    async def user(request: Request) -> None:
        while time.perf_counter() < stop_at:
            sample = await timed(client, request)
            if recording:
                phase.samples.append(sample)
            await asyncio.sleep(0)  # let the other users go even if the reply was instant

    stop_at = time.perf_counter() + warm_up
    await asyncio.gather(*(user(r) for r in requests))
    recording = True
    started = time.perf_counter()
    stop_at = started + seconds
    await asyncio.gather(*(user(r) for r in requests))
    phase.seconds = time.perf_counter() - started
    return phase


# --- the simulated users ------------------------------------------------------------------------


@dataclass(slots=True)
class Account:
    email: str
    password: str = field(repr=False)
    token: str = field(default="", repr=False)


@dataclass(frozen=True, slots=True)
class Target:
    organization_id: uuid.UUID
    knowledge_base_id: uuid.UUID
    questions: tuple[str, ...]


async def login(client: httpx.AsyncClient, account: Account) -> httpx.Response:
    return await client.post(
        f"{API}/auth/login", json={"email": account.email, "password": account.password}
    )


async def sign_in(client: httpx.AsyncClient, accounts: Sequence[Account]) -> None:
    for account in accounts:
        response = await login(client, account)
        response.raise_for_status()
        account.token = response.json()["access_token"]


def scenario_requests(scenario: str, accounts: Sequence[Account], target: Target) -> list[Request]:
    """One request function per account: each call sends that user's next request."""
    org = f"{API}/orgs/{target.organization_id}"

    def headers(account: Account) -> dict[str, str]:
        return {"Authorization": f"Bearer {account.token}"}

    def make(number: int, account: Account) -> Request:
        asked = 0
        conversation: str | None = None

        def question() -> str:
            nonlocal asked
            asked += 1
            return target.questions[(number * 7 + asked) % len(target.questions)]

        async def request(client: httpx.AsyncClient) -> httpx.Response:
            nonlocal conversation
            if scenario == "login":
                return await login(client, account)
            if scenario == "list":
                return await client.get(
                    f"{org}/knowledge-bases/{target.knowledge_base_id}/documents",
                    headers=headers(account),
                )
            if scenario == "search":
                return await client.post(
                    f"{org}/search", json={"query": question()}, headers=headers(account)
                )
            if conversation is None or asked % QUESTIONS_PER_CONVERSATION == 0:
                created = await client.post(
                    f"{org}/conversations",
                    json={"knowledge_base_id": str(target.knowledge_base_id)},
                    headers=headers(account),
                )
                created.raise_for_status()
                conversation = created.json()["id"]
            return await client.post(
                f"{org}/conversations/{conversation}/messages",
                json={"content": question()},
                headers=headers(account),
            )

        return request

    return [make(n, a) for n, a in enumerate(accounts)]


# --- the server under test ----------------------------------------------------------------------


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def server_environment(settings: Settings, rate_limit_prefix: str) -> dict[str, str]:
    """What the API process gets on top of the developer's environment: the throwaway
    places, the fake model and the raised rate limits. No secret is set or changed here."""
    limits = (
        "LOGIN_PER_IP_PER_MINUTE",
        "LOGIN_PER_EMAIL_PER_MINUTE",
        "SEARCH_PER_USER_PER_MINUTE",
        "ASK_PER_USER_PER_MINUTE",
        "ASK_PER_USER_PER_HOUR",
    )
    return {
        "CORTEX_DATABASE__NAME": settings.database.name,
        "CORTEX_QDRANT__COLLECTION_PREFIX": settings.qdrant.collection_prefix,
        "CORTEX_STORAGE__BACKEND": "local",
        "CORTEX_STORAGE__LOCAL_ROOT": str(settings.storage.local_root),
        "CORTEX_EMBEDDINGS__CACHE_DIR": str(settings.embeddings.cache_dir),
        "CORTEX_LLM__PROVIDER": "fake",
        "CORTEX_RATE_LIMIT__KEY_PREFIX": rate_limit_prefix,
        "CORTEX_LOG_LEVEL": "WARNING",
        **{f"CORTEX_RATE_LIMIT__{name}": str(UNLIMITED) for name in limits},
    }


def server_command(port: int) -> list[str]:
    # As in the Docker image (one worker). Windows needs the selector loop for psycopg.
    loop = "asyncio:SelectorEventLoop" if sys.platform == "win32" else "asyncio"
    return [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:create_app",
        "--factory",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--loop",
        loop,
        "--no-server-header",
        "--no-access-log",
    ]


async def wait_ready(client: httpx.AsyncClient, server: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + 120  # loading the embedding models takes a while
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f"the API exited with code {server.returncode}")
        try:
            if (await client.get(f"{API}/health/ready")).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        await asyncio.sleep(1)
    raise RuntimeError("the API did not become ready within 120 s")


async def clear_rate_limits(settings: Settings, prefix: str) -> int:
    """Delete the server's rate-limit counters under ``prefix`` (they would expire within
    the hour anyway); returns how many there were."""
    client = redis.from_url(settings.redis.url.get_secret_value())
    try:
        keys = [key async for key in client.scan_iter(match=f"{prefix}:*")]
        if keys:
            await client.delete(*keys)
        return len(keys)
    finally:
        await client.aclose()


# --- the run ------------------------------------------------------------------------------------


async def prepare(
    settings: Settings, folder: Path, documents: int | None, accounts: int
) -> tuple[Indexed, list[Account]]:
    """Index the corpus, then add ``accounts`` members with random passwords."""
    files = load_files()[:documents]
    engine = create_engine(settings, application_name="cortex-load-test")
    indexing = IndexingServices.create(settings)
    try:
        factory = create_session_factory(engine)
        storage = LocalStorage(folder / "files")
        indexed = await index_corpus(factory, settings, indexing, storage, files)
        print(f"Indexed {len(files)} documents in {indexed.seconds:.0f} s", file=sys.stderr)
        hasher = PasswordHasher()
        made: list[Account] = []
        async with factory() as session:
            owner = await session.get(User, indexed.owner_id)
            if owner is None:
                raise RuntimeError("the evaluation owner was not created")
            ctx = OrgContext(
                organization_id=indexed.organization_id, user=owner, role=OrgRole.OWNER
            )
            for number in range(accounts):
                account = Account(f"load-{number}@example.invalid", secrets.token_urlsafe(18))
                session.add(
                    User(
                        email=account.email,
                        password_hash=await hasher.hash_async(account.password),
                        full_name=f"Load {number}",
                    )
                )
                await session.flush()
                await OrganizationService(session).add_member(
                    ctx, email=account.email, role=OrgRole.ADMIN
                )
                made.append(account)
            await session.commit()
    finally:
        await indexing.aclose()  # the API loads its own copy
        await engine.dispose()
    return indexed, made


async def run(
    base: Settings,
    database: str,
    folder: Path,
    *,
    users: Sequence[int],
    seconds: float,
    scenarios: Sequence[str],
    documents: int | None,
) -> dict[str, Any]:
    settings = eval_settings(base, database, folder / "files")
    questions = tuple(q.question for q in load_questions(QUESTIONS))
    phases: list[Phase] = []
    log = folder / "api.log"
    server: subprocess.Popen[bytes] | None = None
    prefix = f"cortex:load:{uuid.uuid4().hex[:8]}"  # the server's rate-limit keys
    try:
        indexed, accounts = await prepare(settings, folder, documents, max(users))
        target = Target(indexed.organization_id, indexed.knowledge_base_id, questions)
        port = free_port()
        env = {**os.environ, **server_environment(settings, prefix)}
        with log.open("wb") as out:
            server = subprocess.Popen(  # noqa: S603, ASYNC220 (own interpreter; starts at once)
                server_command(port), cwd=BACKEND, env=env, stdout=out, stderr=subprocess.STDOUT
            )
        limits = httpx.Limits(max_connections=max(users) + 4)
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", timeout=60, limits=limits
        ) as client:
            await wait_ready(client, server)
            for scenario in scenarios:
                for count in users:
                    chosen = accounts[:count]
                    await sign_in(client, chosen)  # fresh tokens; not measured
                    phase = await run_phase(
                        client, scenario, scenario_requests(scenario, chosen, target), seconds
                    )
                    phases.append(phase)
                    s = phase.summary()
                    p50 = s["latency_ms"]["p50"] if s["latency_ms"] else float("nan")
                    print(
                        f"  {scenario} x{count}: {s['throughput_rps']:.1f} req/s,"
                        f" p50 {p50:.0f} ms, errors {s['errors'] or 0}",
                        file=sys.stderr,
                    )
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=20)
            except subprocess.TimeoutExpired:
                server.kill()
        await drop_collections(settings)
        await clear_rate_limits(settings, prefix)
    return {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "documents": len(indexed.documents),
        "seconds_per_phase": seconds,
        "warm_up_seconds": WARM_UP_SECONDS,
        "llm": "fake",
        "rate_limits": "raised to 1,000,000 per window",
        "server": "uvicorn, 1 worker, " + " ".join(server_command(0)[5:]),
        "phases": [p.summary() for p in phases],
    }


def table(phases: Sequence[dict[str, Any]]) -> str:
    lines = [
        "| Scenario | Users | Requests | Errors | Req/s | p50 ms | p95 ms | p99 ms |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for p in phases:
        latency = p["latency_ms"] or {}
        errors = sum(p["errors"].values())
        cells = [f"{latency[k]:.0f}" if k in latency else "n/a" for k in ("p50", "p95", "p99")]
        lines.append(
            f"| {p['scenario']} | {p['users']} | {p['requests']} | {errors} "
            f"| {p['throughput_rps']:.1f} | " + " | ".join(cells) + " |"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--users", nargs="+", type=int, default=[1, 4, 8])
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--scenarios", nargs="+", choices=SCENARIOS, default=list(SCENARIOS))
    parser.add_argument("--documents", type=int, help="index only the first N corpus files")
    args = parser.parse_args(argv)
    if min(args.users) < 1 or args.seconds <= 0:
        parser.error("--users must be at least 1 and --seconds positive")
    base = Settings()
    results = run_isolated(
        base,
        lambda database, folder: run(
            base,
            database,
            folder,
            users=args.users,
            seconds=args.seconds,
            scenarios=args.scenarios,
            documents=args.documents,
        ),
    )
    RUNS.mkdir(parents=True, exist_ok=True)
    out = RUNS / f"load-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(table(results["phases"]))
    print(f"\nFull results: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
