"""Database query analysis (TASK-14.06): the SQL behind the API's common requests, its cost
and its plans.

    uv run python -m scripts.db_analysis                      # 40 organizations of history
    uv run python -m scripts.db_analysis --tenants 5 --documents 2

Needs the Compose services (PostgreSQL with ``pg_stat_statements`` preloaded, as in
``infra/compose``) and the built corpus. Like the evaluations it works in a throwaway
database, Qdrant prefix, Redis prefix and folder, all removed afterwards.

1. **Data**: the corpus is indexed for one organization (with two admin accounts), and
   ``--tenants`` organizations get the demo seed's 90 days of history (knowledge bases,
   documents, conversations, messages, citations, usage events), so tables have the size of
   a small installation and every query has other organizations' rows to skip. The first of
   them also belongs to the analysis account, so its lists and reports are read at full size.
2. **Requests**: the API runs **in this process** (ASGI, the fake language model) and every
   common request is sent ``--rounds`` times: login, the account, organizations, knowledge
   bases, a document list and its next page, a document, search, ask, conversations and
   messages, and the three analytics reports. A SQLAlchemy listener on the API's own engine
   records each statement with the request that sent it, its time and one set of its
   parameters.
3. **Plans**: each distinct statement is run again with those parameters under
   ``EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`` in a transaction that is rolled back (writes
   are undone). A sequential scan of a table holding more than ``SEQ_SCAN_ROWS`` rows is
   flagged. ``pg_stat_statements`` gives the server's own totals for this database only.

Results go to ``eval/runs/db-<time>.json`` and a summary to stdout.
"""

import argparse
import contextvars
import json
import random
import sys
import time
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg
from psycopg import sql
from sqlalchemy import event, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings
from app.database.session import create_engine, create_session_factory
from app.main import create_app
from app.models import Organization, OrganizationMembership, OrgRole, User
from app.rag.evaluation.questions import load_questions
from app.rag.llm import FakeLLM
from scripts.eval_questions import QUESTIONS
from scripts.eval_retrieval import RUNS, drop_collections, eval_settings, run_isolated
from scripts.load_test import UNLIMITED, Account, clear_rate_limits, prepare
from scripts.seed_demo import build_plan

API = "/api/v1"
SEQ_SCAN_ROWS = 1_000  # a sequential scan over more rows than this is worth a look
TOP = 25  # statements shown in the summary, by total time (all are explained)
LISTS = {"documents", "documents_next_page", "conversations", "messages"}  # keyset pages


# --- recording the SQL --------------------------------------------------------------------------

_request: contextvars.ContextVar[str] = contextvars.ContextVar("request", default="setup")


@dataclass(slots=True)
class Statement:
    sql: str
    parameters: Any  # one set, to explain it with
    requests: set[str] = field(default_factory=set)
    calls: int = 0
    seconds: float = 0.0

    @property
    def is_read(self) -> bool:
        return self.sql.lstrip().upper().startswith(("SELECT", "WITH"))


class Recorder:
    """Every statement an engine runs while ``recording``, grouped by its text."""

    def __init__(self) -> None:
        self.statements: dict[str, Statement] = {}
        self.recording = False

    def attach(self, engine: Engine) -> None:
        event.listen(engine, "before_cursor_execute", self._before)
        event.listen(engine, "after_cursor_execute", self._after)

    def _before(self, conn: Connection, cursor: Any, sql: str, params: Any, *_: Any) -> None:
        conn.info.setdefault("started", []).append(time.perf_counter())

    def _after(self, conn: Connection, cursor: Any, sql: str, params: Any, *_: Any) -> None:
        elapsed = time.perf_counter() - conn.info["started"].pop()
        if not self.recording:
            return
        statement = self.statements.get(sql)
        if statement is None:
            statement = self.statements[sql] = Statement(sql, params)
        statement.requests.add(_request.get())
        statement.calls += 1
        statement.seconds += elapsed


# --- the plans ----------------------------------------------------------------------------------


def walk(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("Plans", []):
        yield from walk(child)


def plan_summary(plan: dict[str, Any], table_rows: dict[str, int]) -> dict[str, Any]:
    """What a plan does: total time, node types, sequential scans of big tables."""
    root = plan["Plan"]
    nodes = list(walk(root))
    seq_scans = [
        {
            "table": n["Relation Name"],
            "table_rows": table_rows.get(n["Relation Name"], 0),
            "rows_returned": n.get("Actual Rows", 0) * n.get("Actual Loops", 1),
            "filter": n.get("Filter"),
        }
        for n in nodes
        if n["Node Type"] == "Seq Scan"
    ]
    return {
        "execution_ms": plan.get("Execution Time"),
        "planning_ms": plan.get("Planning Time"),
        "nodes": sorted({n["Node Type"] for n in nodes}),
        "indexes": sorted({n["Index Name"] for n in nodes if "Index Name" in n}),
        "seq_scans": seq_scans,
        "flagged": [s for s in seq_scans if s["table_rows"] > SEQ_SCAN_ROWS],
        "shared_hit": root.get("Shared Hit Blocks", 0),
        "shared_read": root.get("Shared Read Blocks", 0),
    }


def explain(
    conn: psycopg.Connection[Any], statement: Statement, *, no_seqscan: bool = False
) -> dict[str, Any]:
    """The plan of one recorded statement with its recorded parameters. Reads are run
    (``ANALYZE``: real times and row counts); writes are only planned, as running them again
    would collide with the rows they already wrote. Both in a transaction rolled back.

    ``no_seqscan``: plan it with sequential scans discouraged. A sequential scan that remains
    means no index can serve the query; one that goes away was only the planner's choice
    for a small table."""
    options = "ANALYZE, BUFFERS, FORMAT JSON" if statement.is_read else "FORMAT JSON"
    try:
        with conn.transaction(force_rollback=True):
            if no_seqscan:
                conn.execute("SET LOCAL enable_seqscan = off")
            row = conn.execute(
                f"EXPLAIN ({options}) " + statement.sql,
                statement.parameters,
            ).fetchone()
        if row is None:
            return {"error": "EXPLAIN returned nothing"}
        return dict(row[0][0])
    except psycopg.Error as exc:
        return {"error": f"{type(exc).__name__}: {str(exc).splitlines()[0]}"}


def table_sizes(conn: psycopg.Connection[Any]) -> dict[str, int]:
    rows = conn.execute(
        "SELECT relname, n_live_tup FROM pg_stat_user_tables ORDER BY n_live_tup DESC"
    ).fetchall()
    return {name: int(count) for name, count in rows}


def top_statements(conn: psycopg.Connection[Any], database: str) -> list[dict[str, Any]]:
    """``pg_stat_statements`` for this database only, by total execution time."""
    rows = conn.execute(
        """
        SELECT s.calls, s.total_exec_time, s.mean_exec_time, s.rows,
               s.shared_blks_hit, s.shared_blks_read, left(s.query, 300)
        FROM pg_stat_statements s JOIN pg_database d ON d.oid = s.dbid
        WHERE d.datname = %s AND s.query NOT ILIKE '%%pg_stat%%'
          AND s.query NOT ILIKE 'EXPLAIN%%'
        ORDER BY s.total_exec_time DESC LIMIT 20
        """,
        (database,),
    ).fetchall()
    keys = ("calls", "total_ms", "mean_ms", "rows", "shared_hit", "shared_read", "query")
    return [dict(zip(keys, row, strict=True)) for row in rows]


def missing_indexes(
    conn: psycopg.Connection[Any], statements: Sequence[Statement]
) -> list[dict[str, Any]]:
    """Reads whose sequential scans remain with sequential scans discouraged: no index can
    serve them. (The planner rightly scans small tables; this asks whether it could not.)"""
    found = []
    for statement in statements:
        if not statement.is_read:
            continue
        plan = explain(conn, statement, no_seqscan=True)
        if "Plan" not in plan:
            continue
        tables = sorted(
            {n["Relation Name"] for n in walk(plan["Plan"]) if n["Node Type"] == "Seq Scan"}
        )
        if tables:
            found.append(
                {"sql": statement.sql, "requests": sorted(statement.requests), "tables": tables}
            )
    return found


SCALES = (1, 10, 30)  # knowledge-base sizes, as multiples of the indexed corpus


def term_statistics_scaling(
    conn: psycopg.Connection[Any], statement: Statement, scales: Sequence[int] = SCALES
) -> list[dict[str, Any]]:
    """The keyword-statistics query (``scope_idf``) on a knowledge base ``scales`` times the
    corpus: its chunks are copied in place (new ids, shifted chunk numbers) in a transaction
    that is rolled back. Each size is measured twice; the second, warm run is kept."""
    results = []
    with conn.transaction(force_rollback=True):
        columns = [
            str(row[0])
            for row in conn.execute(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_schema = current_schema() AND table_name = 'document_chunks'"
                " ORDER BY ordinal_position"
            ).fetchall()
        ]
        made = 1
        for scale in scales:
            while made < scale:
                copied = sql.SQL(", ").join(
                    sql.SQL("gen_random_uuid()")
                    if c == "id"
                    else sql.SQL("{} + {}").format(sql.Identifier(c), sql.Literal(made * 1_000_000))
                    if c == "chunk_index"
                    else sql.Identifier(c)
                    for c in columns
                )
                conn.execute(
                    sql.SQL(
                        "INSERT INTO document_chunks ({}) SELECT {} FROM document_chunks"
                        " WHERE chunk_index < 1000000"
                    ).format(sql.SQL(", ").join(sql.Identifier(c) for c in columns), copied)
                )
                made += 1
            conn.execute("ANALYZE document_chunks")
            chunks = conn.execute("SELECT count(*) FROM document_chunks").fetchone()
            for _ in range(2):
                row = conn.execute(
                    "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + statement.sql,
                    statement.parameters,
                ).fetchone()
            if row is None or chunks is None:
                raise RuntimeError("the scaling measurement returned nothing")
            plan = row[0][0]
            results.append(
                {
                    "scale": scale,
                    "chunks": int(chunks[0]),
                    "execution_ms": plan["Execution Time"],
                    "nodes": sorted({n["Node Type"] for n in walk(plan["Plan"])}),
                    "indexes": sorted(
                        {n["Index Name"] for n in walk(plan["Plan"]) if "Index Name" in n}
                    ),
                }
            )
    return results


def term_statistics_statement(statements: Sequence[Statement]) -> Statement | None:
    """The recorded keyword-statistics query with the most query terms."""
    found = [s for s in statements if "sparse_term_ids @>" in s.sql]
    return max(found, key=lambda s: s.sql.count("@>"), default=None)


# --- the data -----------------------------------------------------------------------------------


async def add_tenants(settings: Settings, tenants: int, member_email: str) -> list[uuid.UUID]:
    """``tenants`` organizations with the demo seed's history, each owned by its own user;
    the account ``member_email`` is also an admin of the first."""
    engine = create_engine(settings, application_name="cortex-db-analysis")
    factory = create_session_factory(engine)
    now = datetime.now(UTC)
    made: list[uuid.UUID] = []
    try:
        for number in range(tenants):
            async with factory() as session:
                owner = User(
                    email=f"tenant-{number}@example.invalid",
                    password_hash="!",  # noqa: S106 (no usable password: nobody signs in)
                    full_name=f"Tenant {number}",
                )
                session.add(owner)
                await session.flush()
                rng = random.Random(f"cortex-db-analysis:{number}")  # noqa: S311
                plan = build_plan(rng=rng, now=now, owner_id=owner.id, settings=settings)
                org_id = uuid.UUID(int=rng.getrandbits(128), version=4)
                created = now - timedelta(days=95)
                session.add(
                    Organization(
                        id=org_id,
                        name=f"Tenant {number}",
                        slug=f"tenant-{number}-{org_id.hex[:6]}",
                        created_by_user_id=owner.id,
                        created_at=created,
                        updated_at=created,
                    )
                )
                await session.flush()
                session.add(
                    OrganizationMembership(
                        organization_id=org_id, user_id=owner.id, role=OrgRole.OWNER
                    )
                )
                for rows in (
                    plan.knowledge_bases,
                    plan.documents,
                    plan.jobs,
                    plan.conversations,
                    plan.messages,
                    plan.citations,
                    plan.usage,
                ):
                    for row in rows:
                        if hasattr(row, "organization_id"):
                            row.organization_id = org_id
                    session.add_all(rows)
                    await session.flush()
                if number == 0:
                    member = await session.scalar(select(User.id).where(User.email == member_email))
                    if member is None:
                        raise RuntimeError("the analysis account was not created")
                    session.add(
                        OrganizationMembership(
                            organization_id=org_id, user_id=member, role=OrgRole.ADMIN
                        )
                    )
                await session.commit()
            made.append(org_id)
    finally:
        await engine.dispose()
    return made


# --- the requests -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Ids:
    org: uuid.UUID  # the corpus organization
    kb: uuid.UUID
    big_org: uuid.UUID | None  # the first tenant, with 90 days of history


async def send(client: httpx.AsyncClient, name: str, method: str, url: str, **kw: Any) -> Any:
    token = _request.set(name)
    try:
        response = await client.request(method, url, **kw)
    finally:
        _request.reset(token)
    if response.status_code >= 400:
        raise RuntimeError(f"{name}: {method} {url} → {response.status_code} {response.text[:200]}")
    return response.json() if response.content else None


async def requests_round(
    client: httpx.AsyncClient, account: Account, ids: Ids, questions: Sequence[str], n: int
) -> None:
    """Every common request once, as the analysis account."""
    login = await send(
        client,
        "login",
        "POST",
        f"{API}/auth/login",
        json={"email": account.email, "password": account.password},
    )
    auth = {"Authorization": f"Bearer {login['access_token']}"}
    org = f"{API}/orgs/{ids.org}"
    await send(client, "me", "GET", f"{API}/auth/me", headers=auth)
    await send(client, "organizations", "GET", f"{API}/orgs", headers=auth)
    await send(client, "knowledge_bases", "GET", f"{org}/knowledge-bases", headers=auth)
    page = await send(
        client,
        "documents",
        "GET",
        f"{org}/knowledge-bases/{ids.kb}/documents",
        params={"limit": 3},
        headers=auth,
    )
    if page.get("next_cursor"):
        await send(
            client,
            "documents_next_page",
            "GET",
            f"{org}/knowledge-bases/{ids.kb}/documents",
            params={"limit": 3, "cursor": page["next_cursor"]},
            headers=auth,
        )
    document = page["items"][0]["id"]
    await send(client, "document", "GET", f"{org}/documents/{document}", headers=auth)
    question = questions[n % len(questions)]
    await send(client, "search", "POST", f"{org}/search", json={"query": question}, headers=auth)
    conversation = await send(
        client,
        "conversation_create",
        "POST",
        f"{org}/conversations",
        json={"knowledge_base_id": str(ids.kb)},
        headers=auth,
    )
    for follow_up in range(2):  # the second question reads the history
        await send(
            client,
            "ask",
            "POST",
            f"{org}/conversations/{conversation['id']}/messages",
            json={"content": questions[(n + follow_up) % len(questions)]},
            headers=auth,
        )
    reports = [ids.org] + ([ids.big_org] if ids.big_org else [])
    for report_org in reports:
        base = f"{API}/orgs/{report_org}"
        await send(client, "conversations", "GET", f"{base}/conversations", headers=auth)
        await send(client, "analytics_usage", "GET", f"{base}/analytics/usage", headers=auth)
        await send(
            client, "analytics_documents", "GET", f"{base}/analytics/documents", headers=auth
        )
        await send(
            client, "analytics_retrieval", "GET", f"{base}/analytics/retrieval", headers=auth
        )
    listed = await send(client, "conversations", "GET", f"{org}/conversations", headers=auth)
    first = listed["items"][0]["id"]
    await send(client, "messages", "GET", f"{org}/conversations/{first}/messages", headers=auth)


# --- the run ------------------------------------------------------------------------------------


def analysis_settings(base: Settings, database: str, folder: Path, prefix: str) -> Settings:
    settings = eval_settings(base, database, folder / "files")
    limits = dict.fromkeys(
        (
            "login_per_ip_per_minute",
            "login_per_email_per_minute",
            "search_per_user_per_minute",
            "ask_per_user_per_minute",
            "ask_per_user_per_hour",
        ),
        UNLIMITED,
    )
    return settings.model_copy(
        update={
            "llm": settings.llm.model_copy(update={"provider": "fake"}),
            "rate_limit": settings.rate_limit.model_copy(update={"key_prefix": prefix, **limits}),
            "log_level": "WARNING",
        }
    )


def admin_conninfo(settings: Settings, database: str) -> str:
    db = settings.database
    return psycopg.conninfo.make_conninfo(
        host=db.host,
        port=db.port,
        user=db.user,
        password=db.password.get_secret_value(),
        dbname=database,
    )


async def run(
    base: Settings,
    database: str,
    folder: Path,
    *,
    tenants: int,
    documents: int | None,
    rounds: int,
) -> dict[str, Any]:
    prefix = f"cortex:dba:{uuid.uuid4().hex[:8]}"
    settings = analysis_settings(base, database, folder, prefix)
    conninfo = admin_conninfo(settings, database)
    with psycopg.connect(conninfo, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
    recorder = Recorder()
    app = None
    try:
        indexed, accounts = await prepare(settings, folder, documents, 1)
        account = accounts[0]
        started = time.perf_counter()
        tenant_ids = await add_tenants(settings, tenants, account.email)
        print(
            f"Added {tenants} organizations in {time.perf_counter() - started:.0f} s",
            file=sys.stderr,
        )
        app = create_app(settings)
        app.state.job_queue.close()
        await app.state.llm.aclose()
        app.state.llm = FakeLLM()
        engine: AsyncEngine = app.state.db_engine
        recorder.attach(engine.sync_engine)
        with psycopg.connect(conninfo, autocommit=True) as conn:
            conn.execute("ANALYZE")  # fresh statistics, as autovacuum would have by now
            conn.execute(
                "SELECT pg_stat_statements_reset(0, (SELECT oid FROM pg_database"
                " WHERE datname = %s), 0)",
                (database,),
            )
        ids = Ids(
            indexed.organization_id,
            indexed.knowledge_base_id,
            tenant_ids[0] if tenant_ids else None,
        )
        questions = [q.question for q in load_questions(QUESTIONS)]
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://analysis") as client:
            await requests_round(client, account, ids, questions, 0)  # warm-up: models load
            recorder.recording = True
            for n in range(1, rounds + 1):
                await requests_round(client, account, ids, questions, n)
            recorder.recording = False
        with psycopg.connect(conninfo) as conn:
            sizes = table_sizes(conn)
            ranked = sorted(recorder.statements.values(), key=lambda s: -s.seconds)
            explained: list[dict[str, Any]] = []
            for statement in ranked:
                plan = explain(conn, statement)
                explained.append(
                    {
                        "sql": statement.sql,
                        "requests": sorted(statement.requests),
                        "calls": statement.calls,
                        "client_total_ms": round(statement.seconds * 1000, 2),
                        "client_mean_ms": round(statement.seconds * 1000 / statement.calls, 2),
                        "plan": plan_summary(plan, sizes) if "Plan" in plan else plan,
                    }
                )
            server = top_statements(conn, database)
            missing = missing_indexes(conn, ranked)
            idf = term_statistics_statement(ranked)
            scaling = term_statistics_scaling(conn, idf) if idf else []
    finally:
        if app is not None:
            for name in (
                "redis",
                "broker",
                "vector_index",
                "embedder",
                "sparse_encoder",
                "reranker",
                "llm",
            ):
                await getattr(app.state, name).aclose()
            await app.state.db_engine.dispose()
        await drop_collections(settings)
        await clear_rate_limits(settings, prefix)
    return {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "tenants": tenants,
        "rounds": rounds,
        "table_rows": sizes,
        "statements": len(recorder.statements),
        "explained": explained,
        "flagged": [s for s in explained if s["plan"].get("flagged")],
        "list_plans": [
            {"requests": s["requests"], "sql": s["sql"], **s["plan"]}
            for s in explained
            if set(s["requests"]) & LISTS and "ORDER BY" in s["sql"] and "Plan" not in s["plan"]
        ],
        "missing_indexes": missing,
        "term_statistics_scaling": scaling,
        "pg_stat_statements": server,
    }


def summary(results: dict[str, Any]) -> str:
    lines = [
        "| # | SQL | Requests | Calls | Mean ms | Run ms | Indexes | Flagged seq scans |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for number, s in enumerate(results["explained"][:TOP], 1):
        plan = s["plan"]
        if "error" in plan:
            cells = ["error", plan["error"][:60], ""]
        else:
            flagged = ", ".join(f"{f['table']} ({f['table_rows']})" for f in plan["flagged"])
            run_ms = plan["execution_ms"]
            cells = [
                "plan only" if run_ms is None else f"{run_ms:.2f}",
                ", ".join(plan["indexes"])[:80],
                flagged,
            ]
        lines.append(
            f"| {number} | `{' '.join(s['sql'].split())[:60]}` "
            f"| {', '.join(s['requests'])[:50]} | {s['calls']} "
            f"| {s['client_mean_ms']:.2f} | " + " | ".join(cells) + " |"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--tenants", type=int, default=40)
    parser.add_argument("--documents", type=int, help="index only the first N corpus files")
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args(argv)
    base = Settings()
    results = run_isolated(
        base,
        lambda database, folder: run(
            base,
            database,
            folder,
            tenants=args.tenants,
            documents=args.documents,
            rounds=args.rounds,
        ),
    )
    RUNS.mkdir(parents=True, exist_ok=True)
    out = RUNS / f"db-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    out.write_text(json.dumps(results, indent=2, default=str) + "\n", encoding="utf-8")
    print(summary(results))
    print(f"\nTable rows: {results['table_rows']}")
    print(f"Statements: {results['statements']}; flagged: {len(results['flagged'])}")
    for plan in results["list_plans"]:
        print(
            f"List {plan['requests']}: {plan['execution_ms']} ms {plan['nodes']} {plan['indexes']}"
        )
    for gap in results["missing_indexes"]:
        query = " ".join(gap["sql"].split())[:120]
        print(f"No index can serve: {gap['tables']} in {gap['requests']}: {query}")
    for size in results["term_statistics_scaling"]:
        ms, nodes = size["execution_ms"], size["nodes"]
        print(f"Keyword statistics over {size['chunks']} chunks: {ms:.1f} ms {nodes}")
    print(f"Full results: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
