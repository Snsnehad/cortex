# Testing

Test strategy and harness (TASK-02.08). Later sections: ingestion benchmark (TASK-07.07), retrieval evaluation (TASK-14.03/14.04), performance results (TASK-14.05).

Retrieval quality and speed per mode (TASK-14.03): [retrieval-evaluation.md](retrieval-evaluation.md).

Answer quality: citations, refusals, faithfulness (TASK-14.04): [answer-evaluation.md](answer-evaluation.md).

API latency and throughput under load (TASK-14.05): [performance.md](performance.md).

Database queries, plans and indexes (TASK-14.06): [database-analysis.md](database-analysis.md).

Evaluation corpus and questions (TASK-14.01, 14.02): [eval/README.md](../../eval/README.md): 10 documents and their licences, 50 labelled questions, how to build and check them.

Ingestion speed and memory: [ingestion-benchmark.md](ingestion-benchmark.md) (TASK-07.07).

Prompt injection: defences, fixtures, automated results and the (pending) real-model run: [prompt-injection.md](prompt-injection.md) (TASK-10.07).

Frontend: [Frontend tests](#frontend-tests) below (TASK-12.12).

## Running tests

From the repository root (or the equivalent `uv run pytest …` in `backend/`):

| Command | What runs | Needs Docker? |
|---|---|---|
| `scripts\dev.cmd test` | everything | yes (PostgreSQL, Redis, Qdrant up) |
| `scripts\dev.cmd test -m "not integration"` | unit tests only (~8 s) | **no**: verified with PostgreSQL stopped |
| `scripts\dev.cmd test tests/integration/test_pagination.py -k cursor` | a subset | yes |
| `scripts\dev.cmd check` | lint + types + all tests: what CI runs, except the coverage gate | yes |
| `scripts\dev.cmd coverage` | all tests under coverage, then the [coverage gate](#coverage-gate) CI applies (about twice as slow) | yes |

## Coverage gate

CI runs the whole backend suite under [coverage.py](https://coverage.readthedocs.io/) and fails when line coverage of the application code drops below its minimum (TASK-14.07):

| Group | Minimum | Measured 2026-12-18 |
|---|---|---|
| `app/` (everything) | 80 % | 98.6 % of 7,933 lines |
| `app/services/` | 85 % | 97.6 % of 1,139 lines |
| `app/rag/` | 85 % | 99.2 % of 2,882 lines |

The check is `scripts/coverage_gate.py`, run on coverage's JSON report: it prints the table and exits 1 when a group is below its minimum, or 2 when a group matches no files (a renamed folder must not make the gate pass by measuring nothing). Locally: `scripts\dev.cmd coverage`, or in `backend/`:

```powershell
uv run coverage run -m pytest
uv run coverage json
uv run python -m scripts.coverage_gate coverage.json
uv run coverage report   # per file; `coverage html` for a browsable report in htmlcov/
```

**Keep `concurrency = ["thread", "greenlet"]`** in `[tool.coverage.run]`. SQLAlchemy's async layer runs database calls in greenlets; without it coverage misses every line after an `await` on the database. That was measured: the services read 82.4 % instead of 97.6 %, and `organizations.py` 61.0 % instead of 90.6 % on the same tests.

Only the test process is measured: code run in a subprocess (the load test's API server) or in the worker containers is not counted.

## Layout

| Folder | Contents | Marker |
|---|---|---|
| `tests/unit/` | Pure Python, in-process app via httpx, fakes for external services | none |
| `tests/integration/` | Real PostgreSQL (scratch databases), Redis, Qdrant | `integration`, added **automatically** by folder (`tests/conftest.py`) |

Other markers: `slow`, `eval` (retrieval evaluation, opt-in), `llm` (real LLM calls, manual only). Markers are strict: a typo fails the run.

## Random order

**pytest-randomly** shuffles the test order on every run, locally and in CI. The seed is printed in the header (`Using --randomly-seed=486786529`).

- Reproduce an order-dependent failure: `pytest -p randomly --randomly-seed=486786529`
- Temporarily disable it: `pytest -p no:randomly`

Verified in TASK-02.08: the same seed gives the same order; different seeds give different orders; three full shuffled runs passed.

## Databases in tests

The development database is **never** touched by tests.

| Fixture (`tests/integration/conftest.py`) | Scope | What you get |
|---|---|---|
| `database_url` | test | An **empty** scratch database (migration tests) |
| `migrated_database_url` | session | One scratch database built by running the **real Alembic migrations**, so tests see exactly the schema production gets |
| `db_engine` | test | Async engine on the migrated DB, with a pool scoped to the test. **Every table is emptied afterwards** |
| `session_factory` | test | `async_sessionmaker` on `db_engine` |
| `test_settings` | test | App `Settings` pointing at the migrated scratch DB |
| `api_app` / `api_client` | test | The real FastAPI app on the scratch DB, plus an httpx client (in-process, no network) |

Scratch databases are named `cortex_migtest_*` / `cortex_modeltest_*` and dropped `WITH (FORCE)` at the end. CI creates and drops them too.

### Isolation strategy (measured, TASK-02.08)

Tests **commit for real**. Several properties can only be tested with separate, concurrent transactions (e.g. three simultaneous identical uploads: exactly one wins), so wrapping each test in a rolled-back transaction or savepoint is not an option.

After each test, all tables are emptied with one round trip of `DELETE` statements (children first). Measured on 12 tables with a pooled connection:

| Approach | Median |
|---|---|
| `TRUNCATE … CASCADE` | 60 ms |
| `DELETE` table by table | 29 ms |
| New connection (auth included), which `NullPool` paid for **every session** | 33 ms |

Switching from `NullPool` + `TRUNCATE` to a per-test pool + `DELETE` took the integration suite from **~43 s to ~28 s**. `test_every_test_starts_with_empty_tables` guards isolation: with random order, a test that leaks rows eventually runs before it and fails it.

## Building test data

**Factories** (`tests/integration/factories.py`) persist rows with unique defaults. Use them when values do not matter:

```python
owner = await create_user(session_factory)
org = await create_org(session_factory, owner=owner)        # owner gets an OWNER membership
await add_member(session_factory, org, await create_user(session_factory), OrgRole.ADMIN)
kb = await create_kb(session_factory, org)
doc = await create_document(session_factory, kb)
```

**Builders** (`tests/integration/db_helpers.py`: `new_user`, `new_org`, `new_kb`, `new_document`) return *unsaved* objects for constraint tests that need full control, e.g. a document with another tenant's `organization_id`. `violated_constraint(exc)` returns the constraint name PostgreSQL reported, so tests assert *which* rule fired.

## API tests against the database

```python
async def test_something(api_app, api_client, session_factory):
    owner = await create_user(session_factory)
    response = await api_client.get("/api/v1/...")
```

`api_client` talks to the real app (middleware, error handlers, dependencies) on the migrated scratch DB. `test_api_client_uses_the_scratch_database` proves it is not the dev DB.

For requests as a particular user, use the `api` fixture and the helpers in `tests/integration/api_helpers.py`:

```python
async def test_something(api, session_factory):
    t = await team(session_factory)            # org + owner/admin/member + an outsider
    response = await api(t["member"], "GET", f"/orgs/{t['org'].id}/knowledge-bases")
    assert code(response) == (200, None)
```

## Conventions

- Async tests: `@pytest.mark.anyio` (or a module-level `pytestmark`). On Windows the fixtures use the selector event loop psycopg needs (ADR-018).
- Prefer asserting **specific** outcomes: the constraint name, the error `code`, exact counts.
- For important safety rules, prove the test has teeth: break the rule temporarily (e.g. weaken a migration), watch the test fail, restore byte-identically. Done for the tenant FKs, the active-job index, membership ownership, citation snapshots and the email index.
- Never call real paid APIs in automated tests; fakes and mocks only (`llm` marker for manual runs).

## Testing concurrency: force the interleaving (lesson from TASK-03.06)

Two in-process requests started with `asyncio.gather` **do not reliably overlap at the critical point**. In TASK-03.06 the first versions of the "two owners demote each other" and "two owners leave at once" tests **passed with the organization lock removed**: the first request finished its count-then-update before the second one counted. The tests looked green and proved nothing. Mutation testing exposed it.

The fix is to force the dangerous interleaving deterministically with a hook at the exact point that matters:

```python
barrier = asyncio.Barrier(2)
original = OrganizationRepository.count_owners

async def count_then_wait(self, organization_id):
    owners = await original(self, organization_id)
    with contextlib.suppress(TimeoutError, asyncio.BrokenBarrierError):
        await asyncio.wait_for(barrier.wait(), timeout=1.0)   # both must have counted
    return owners

monkeypatch.setattr(OrganizationRepository, "count_owners", count_then_wait)
```

- **Without the lock**, both requests count "2 owners" and pass the barrier together: the organization ends with 0 owners and the test fails (3/3 runs).
- **With the lock**, the second request is still waiting for the lock, the first gives up at the barrier after 1 s and finishes alone; the second then counts 1 and is refused.

Likewise, a "stale role" test that demoted the actor *before* the request never exercised the stale window (the org check at the start of the request already saw the new role). The working test demotes the actor from inside the `lock` call, i.e. after the org check and before the lock.

**Rule:** every concurrency test must be proven by a mutation that removes the protection it is about.

## Tenant isolation: every route is probed (TASK-03.08)

`tests/integration/tenancy.py` classifies **every** API operation, either as an `IsolationCase` (lives under `/orgs/{org_id}`) or in `NOT_TENANT_SCOPED` with a reason. `tests/integration/test_tenant_isolation.py` then checks, for every case:

| Probe | Caller | Request | Expected |
|---|---|---|---|
| Foreign organization | B's owner, admin and member | A's org id | 404, body identical to an unknown org id; database unchanged |
| Foreign resource | B's owner | B's org id + A's resource ids | 404, body identical to an unknown resource id; database unchanged |
| Positive control | A's owner | A's org id + A's resources | `ok_status` (proves the probes hit a real route) |

"Database unchanged" compares every row of every table before and after, so a side effect that happens before the 404 is caught too.

**When you add a route:** the build fails (`test_every_route_is_classified`) until you add it to the registry.

1. Under `/orgs/{org_id}`: add an `IsolationCase(method, path, body=..., ok_status=..., resource_params=(...))`. The path is exactly as FastAPI declares it. `body` must be valid, so the probe reaches the tenant check and the positive control succeeds.
2. A new kind of resource in the path (e.g. `{kb_id}`): create one in organization A in `build_world` and add it to `resources_a`.
3. Not tenant-scoped (no organization in the path): add it to `NOT_TENANT_SCOPED` with the reason. Routes under `/orgs/{org_id}` can never be excused this way.

Routes are discovered from the OpenAPI schema; `include_in_schema=False` under `app/` is forbidden by a test so nothing can hide from the registry.

## Frontend tests

Vitest with Testing Library in jsdom (TASK-12.01, 12.12). From `frontend/`:

| Command | What runs |
|---|---|
| `npm test` | every test |
| `npx vitest run src/features/chat` | one feature |
| `npm run test:coverage` | every test, then coverage of the API services, stores and shared libraries and hooks: **each file** must reach 80 % of statements, branches, functions and lines, or the run fails. CI runs this. An HTML report lands in `frontend/coverage/` (ignored by git). |

**Measured (2026-12-09, TASK-12.12)**: 514 tests in 14 files; covered code 98.9 % statements, 95.5 % branches, 97.9 % functions, 99.4 % lines; the lowest file, `hooks/use-mobile.ts`, is at 80 % of functions. Stores (`auth`, `org`, `session`, `ui`) are at 100 %. Pages and components are not in the threshold: each feature has its own test file that renders it through the real routes (`src/features/*/*.test.tsx`, `src/routes/shell.test.tsx`).

Conventions the test files share:

* **The API is mocked at `@/lib/api`** with `vi.fn()` per call used; the service modules themselves are tested against a recording `fetch` (`src/api/services.test.ts`: every call's method, address, body and whether the token is sent), and the client against scripted responses (`client.test.ts`: refresh once for many requests, retries, errors, uploads).
* **Pages are rendered through the real routes** (`createMemoryRouter(routes, …)`) with the stores set directly (`useAuthStore.setState`), and reset to their initial state before each test.
* **Late answers** use a `deferred()` promise to check loading, kept frames and that a previous organization's answer is never shown.
* **Dates**: `vi.useFakeTimers({ toFake: ['Date'] })` for "today"; UTC behaviour is checked with `vi.stubEnv('TZ', 'America/New_York')` so it fails on a machine in UTC too.
* Each task ran a **mutation check** (a scratch script that breaks one line at a time and expects a test to fail); survivors became tests or are recorded as equivalent in TASK_TRACKER.md.

**Not done: Playwright smoke tests** (a stretch in PROJECT_PLAN.md and first on its cut list): a browser download for every CI run and machine for flows the page tests already cover through the real routes; each page was instead checked by hand against the real local API when it was built (TASK_TRACKER.md, per task).
