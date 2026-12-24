# Cortex — Session Log

Newest session first. Each entry is the handoff for the next session.

---

## Session 1 — 2026-11-26

**Phase:** PHASE-00 (Planning & architecture) — complete pending your approval.

**Tasks completed / moved**
- TASK-00.01 COMPLETED — environment inspected.
- TASK-00.02 … 00.06 NEEDS_REVIEW — planning documents written.
- TASK-00.07 BLOCKED — waiting for plan approval.

**Environment findings**
- `D:` accessible, ~118 GB free. `D:\Projects\Cortex` did not exist → created.
- Python: no system `python` on PATH (Windows Store alias only). `uv 0.13.6` installed with CPython 3.12.16 and 3.13.18 → use uv.
- Docker Desktop 29.9.2, Compose v5.6.1, daemon running, 12 CPUs, **~2.8 GB RAM allocated** (recommend 6–8 GB).
- Git 2.56 installed. Repo **not** initialised yet (TASK-01.01).
- **Node.js/npm not installed** (needed in Phase 12).

**Files created**
- Root: PROJECT_PLAN.md, TASK_TRACKER.md, ARCHITECTURE.md, DATABASE_DESIGN.md, API_SPECIFICATION.md, TECH_STACK.md, DEVELOPMENT_GUIDELINES.md, DECISIONS.md, CHANGELOG.md, SESSION_LOG.md, README.md
- `docs/{architecture,database,api,development,deployment,testing,decisions}/README.md`

**Decisions made (Proposed, see DECISIONS.md):** ADR-001 … ADR-015. Open questions P-1 … P-5.

**Commands executed:** read-only environment checks (`Get-PSDrive`, `Get-Command`, `uv python list`, `docker info`, version checks); `New-Item -ItemType Directory` for the project and docs folders.

**Tests executed:** none (no code yet).

**Blockers:** plan approval; B-01 Node missing; B-02 Docker memory; B-03 LLM provider/key; B-04 Git remote.

**Known bugs:** none.

**Update (same session, after approval):**
- Plan approved in chat → PHASE-00 COMPLETED; ADR-001…015 Accepted. P-4 answered: repo goes to your **personal** GitHub. P-1, P-2, P-3, P-5 unanswered → recommended defaults apply.
- TASK-01.01 IN_PROGRESS: `git init -b main`; created `.gitignore`, `.gitattributes`, `.editorconfig`.
- Fixed in my own draft: an unanchored `storage/` ignore rule would have hidden the source package `backend/app/storage/`; runtime-data folders are now anchored to the repo root.
- Test: `git check-ignore --no-index -v` matrix → 18/18 secret/cache/runtime paths ignored, 8/8 source/docs paths kept (incl. `.env.example`, `backend/app/storage/*.py`). PASS.
- Found: global git identity and `gh` login are both the **work** account (`snehad-bot`, SSH). The initial commit is held until a repo-local personal identity is set (B-04).

- Repo-local identity set (Snsnehad, personal Gmail) and initial commit made → **TASK-01.01 COMPLETED**. Global work identity untouched.

- Created public repo https://github.com/Snsnehad/cortex and pushed `main` (B-04 resolved). Note: `gh` active account is now Snsnehad — for yenta work run `gh auth switch -u snehad-bot`.

- **TASK-01.02 COMPLETED** on branch `feat/TASK-01.02-backend-scaffold` (merged to `main`): `backend/pyproject.toml` (ruff, strict mypy, pytest config), `uv.lock`, 23 documented `app` packages, test layout. Commands: `uv add --dev ruff mypy pytest`, `uv run ruff check`, `uv run ruff format --check`, `uv run mypy`, `uv run pytest`. Results: all pass; pytest 25 passed; a deliberate stray folder without `__init__.py` made the layout test fail as intended (then removed).
- Decision: no runtime dependencies yet; each is added by the task that first needs it. `uv link-mode=copy` because cache (C:) and project (D:) are on different drives.

- **TASK-01.03 COMPLETED** (branch `feat/TASK-01.03-settings`, merged to `main`): `app/config/settings.py` with groups database, redis, qdrant, storage, auth, embeddings, llm, rag; `.env.example` at repo root. Added deps pydantic 2.14.4, pydantic-settings 2.16.3 + pydantic mypy plugin. Results: ruff/format/mypy pass, pytest 53 passed (28 new); negative checks all failed as intended (see tracker). New ADR-016.

- **TASK-01.04 COMPLETED** (branch `feat/TASK-01.04-compose-infra`, merged to `main`). Docker Desktop was not running at session time → started it. First `up` failed: host port 6379 held by the **yenta-redis** work container (also `chatbot-qdrant-1` maps 6333) → Cortex moved to host ports 15432/16379/16333/16334; settings defaults, `.env.example` and a test updated to match (ADR-017). Verified: all healthy, config in effect, Qdrant non-root, health-check negatives, localhost-only (not on LAN), volume persistence across down/up. Work containers untouched. Cortex stack left **running**.

- Order changed with approval: TASK-01.06 before 01.05.
- **TASK-01.06 COMPLETED** (branch `feat/TASK-01.06-app-factory-health`, merged to `main`): app factory, `/api/v1/health/live` + `/ready`, HealthService with concurrent 2 s-bounded checks, settings on `app.state`. Deps added: fastapi 0.165.0, uvicorn 0.54.0, psycopg[binary] 3.3.9, redis 8.2.0, httpx 0.28.1. Tests: 68 passed (15 new; 2 integration vs live stack). Manual: real uvicorn, stop/start redis and postgres → 503/200 transitions as expected.
- Found + fixed (ADR-018): `localhost` costs 2–10 s per async connection on Windows → defaults now `127.0.0.1`; psycopg async fails on the Proactor loop → selector loop in tests and `--loop asyncio:SelectorEventLoop` for non-reload uvicorn on Windows.
- Mistake caught: first manual run left a stray uvicorn running (cleanup matched `python.exe` by a pattern that missed `uvicorn.exe"`), so a later run hit the old server. Now stopped by port owner; documented.

- **TASK-01.05 COMPLETED** (branch `feat/TASK-01.05-api-dockerfile`, merged): `backend/Dockerfile` (python:3.12.16-slim-trixie, uv 0.13.6, two stages), `.dockerignore`, compose `api` service (profile `app`, 127.0.0.1:18000, read-only, cap_drop ALL, no-new-privileges). All verification passed (see tracker). Found + fixed: uvloop log spam during outages → `--loop asyncio` (ADR-019), proven with a side-by-side probe container (removed). API container stopped after verification; infra left running.

- **TASK-01.07 COMPLETED** (branch `feat/TASK-01.07-structured-logging`, merged): structlog 26.1.0; `app/core/logging.py` (one pipeline, redaction), `app/middleware/request_context.py` (pure ASGI), new setting `log_format`. Tests 119 passed (51 new). Verified in the container (see tracker). Issues found + fixed: stale-stdout handler (pytest closes setup-phase capture streams) → per-record `sys.stdout`; empty-user URL credentials; uvicorn `color_message` noise.
- Known gap: an unhandled exception is logged by our middleware (with request_id) and also by uvicorn (without) until the error handling in TASK-02.06.

- **TASK-01.08 COMPLETED** (branch `feat/TASK-01.08-dev-scripts`, merged): `scripts/dev.ps1` (PS 5.1, pure ASCII, CRLF) + `scripts/dev.cmd` (per-process ExecutionPolicy Bypass: the machine policy is Restricted by default). Fixed during task: PowerShell param binding would have captured pytest flags (-m, -p→-Port, -v→-Verbose) → manual argument parsing. Every command run and verified (see tracker). Real `reset` not run (destructive).

- TASK-01.09 IN PROGRESS: `.github/workflows/ci.yml` written (actions SHA-pinned, read-only token), actionlint clean, pushed on branch `feat/TASK-01.09-ci`, PR #1 opened: https://github.com/Snsnehad/cortex/pull/1. Waiting for the first run.

- **TASK-01.09 COMPLETED**: PR #1 CI green on db60f78 (Backend: 119 passed on Linux incl. integration; Image: healthy, uid 10001, JSON logs). PR #1 merged by fast-forward; main push run 45812054140 SUCCESS. Auto-fix could not be enabled (repo outside the session folder).
- **PHASE-01 COMPLETED (9/9).**

- **TASK-02.01 COMPLETED**: SQLAlchemy 2.1.9 (asyncio), Base + naming convention, UUIDPrimaryKeyMixin (own RFC 9562 UUIDv7), TimestampMixin (server now(), eager_defaults for async-safe reads), create_engine (pre_ping, recycle, application_name), DbSession dependency (rollback on error), engine on app.state + lifespan dispose. 140 tests passed; no leaks after 100 requests (pool and pg_stat_activity).

- **TASK-02.02 COMPLETED**: Alembic 1.20.1 async env (URL from settings or `config.attributes`; JSON logging; selector loop on Windows; compare_type + compare_server_default), typed revision template, UTC date-prefixed file names, ruff post-write hooks, model registry in `app/models/__init__.py`, `dev migrate` / `dev revision`, migrations in the Docker image. Tests, each on a scratch DB dropped WITH FORCE: no URL in ini, single head, round trip, stairway, drift, offline SQL. 146 passed.
- Proof with a temporary probe model (removed afterwards): the drift test failed without a migration; `dev revision` generated a correctly named, formatted file; all tests passed; a deliberately broken `downgrade()` made round trip + stairway fail; `dev migrate` and `migrate -1` worked on the dev DB.
- Slips caught: (1) my first restore of the deliberately broken probe revision used the wrong backup path; detected by checking the file, restored from the real backup, re-tested before cleanup. (2) A long docs-update shell script failed to parse; verified nothing had been applied, then redid the edits with direct file edits.

- **TASK-02.03 COMPLETED**: models User, Organization, OrganizationMembership (+ OrgRole StrEnum with rank/at_least), RefreshToken; relationships lazy="raise" + passive_deletes; first migration 05181d5746d1 (dev DB migrated). New shared fixtures in tests/integration/conftest.py: `database_url` (empty scratch DB) and session-scoped `migrated_database_url` (built by the real migration). 167 tests passed.
- **Bug caught in hand review**: `func.lower("email")` made autogenerate emit an index on `lower('email')`, a constant that allows ONE user in total. Fixed (index built from `User.email`), migration regenerated, and a positive test added. Proven: with the bug reintroduced, `test_different_emails_can_both_register` fails while the duplicate-rejection test still passes. A negative-only test would have missed it.

- **TASK-02.04 COMPLETED**: models KnowledgeBase, Document (+DocumentStatus, chunk_id uuid5), DocumentChunk (no id default by design), ProcessingJob (+JobType/JobStatus/JobStage, ACTIVE_JOB_STATUSES); migration 6228847616cc (dev DB migrated). Shared test infrastructure: `db_engine` / `session_factory` fixtures (truncate every table after each test) and `tests/integration/db_helpers.py`. 198 tests passed.
- **Design strengthened** (recorded in DATABASE_DESIGN §4): chunks and jobs now have composite tenant FKs instead of trusting the worker; chunks also pin their knowledge base, the future vector-search filter.
- Proofs: three concurrent identical uploads → exactly one wins (partial unique index, no app lock). Mutations: a single-column KB FK lets a cross-tenant document in; a non-unique active-job index allows a second active job. Both tests fail as intended; migration restored byte-identical.
- Learned: SQLAlchemy itself warns (an error under our policy) when a chunk is flushed without an id; the test now covers both the ORM and the database layer.

- **TASK-02.05 COMPLETED**: models Conversation (KB tenant FK + membership ownership FK), Message (+MessageRole/MessageStatus), MessageCitation (snapshot, SET NULL links), UsageEvent (+UsageEventType, numeric(12,6) cost, no FKs to document/message); `CreatedAtMixin` for append-only rows; migration ba17b2b568e9 (dev DB migrated). 214 tests passed.
- **Design strengthened**: conversation ownership tied to membership (ADR-020). Consequence: removing a member deletes their private conversations in that org. **Flagged to the user as open to veto** (alternatives: RESTRICT or soft-archive).
- The migration safety net caught a real model/migration mismatch: `Float(precision=24)` in the model versus `REAL` reflected from the DB. Fixed in both.
- My test's float demonstration was wrong: Python 3.12's `sum()` uses compensated summation, so 10×0.1 == 1.0. It now demonstrates with `0.1 + 0.2 != 0.3`; the database assertion (exact Decimal 1.000123) was correct all along.
- Mutation proofs: a plain user FK lets a non-member own a conversation; CASCADE citations disappear with their document. Both tests fail as intended; migration restored byte-identical.
- Tooling note: a PowerShell `Remove-Item Env:...` cleanup was blocked by a safety hook (misread as a path); env vars are now set inline via `cmd /c "set X=...&& ..."`.

- TASK-02.05 CI on main: run 45819950502 SUCCESS (214 passed).
- **TASK-02.06 COMPLETED**: `app/core/errors.py` (AppError + Authentication, PermissionDenied, NotFound, Conflict, PayloadTooLarge, UnsupportedMediaType, ValidationFailed, RateLimited, UpstreamUnavailable; no web-framework imports), `app/api/errors.py` (STATUS_BY_ERROR, envelope builder, handlers for AppError / HTTPException / RequestValidationError), `app/schemas/errors.py`. RequestContextMiddleware now answers unexpected exceptions with the generic 500 itself (no re-raise unless the response already started), which removes the duplicate uvicorn traceback from TASK-01.07. 241 tests passed.
- Security fixes over FastAPI defaults: the 422 no longer echoes submitted input (password test); the 500 never includes exception text.
- Verified on a real uvicorn (throwaway factory in the scratchpad, not committed): 1 structured traceback with request_id, 0 uvicorn duplicates, secret redacted.
- My test slip: a leak check for the word "crash" matched my own request id "req-crash"; renamed the id, kept the check strict.

- TASK-02.06 CI on main: run 45821092406 SUCCESS (241 passed).
- **TASK-02.07 COMPLETED**: signed `CursorCodec` (HMAC-SHA256 truncated to 128 bits, key derived from the JWT secret, scope-bound), `KeysetOrder` / `apply_keyset` / `fetch_page` (row-value comparison, LIMIT n+1, no COUNT), `Page[T]` schema, `PageParams` / `CursorCodecDep` dependencies, new `BadRequestError` (400) with `INVALID_CURSOR`. Adopted PEP 695 generic syntax (ruff UP046/UP047). 276 tests passed.
- Decision: cursor errors are 400 (the spec's "malformed"), `limit` errors 422; every cursor failure gives the same response (reveals nothing about why).
- Query plan checked in a rolled-back transaction with 20k rows: page 1 and a ~9,000-deep page each read 22 index rows. Follow-up recorded on TASK-14.06: incremental sort on id for timestamp ties.
- My test slip: set pydantic `from_attributes` after class creation (no effect); now declared in the class.

- TASK-02.07 CI on main: run 45822653574 SUCCESS (276 passed).
- **TASK-02.08 COMPLETED → PHASE-02 COMPLETED (8/8).** pytest-randomly 5.1.0 (always on; seed printed), integration auto-marker by folder, `factories.py`, `test_settings` / `api_app` / `api_client` fixtures on the migrated scratch DB, `test_harness.py`, docs/testing/README.md. 281 tests passed.
- Isolation measured instead of assumed: TRUNCATE 60 ms vs DELETE 29 ms (12 tables), but the larger cost was NullPool opening a new connection (33 ms) for every session. A per-test pool plus one-round-trip DELETE took the integration suite from ~43 s to ~28 s. Savepoint rollback rejected: the concurrency tests need separate committed transactions.
- Verified: random order is real (same seed = same order, different seeds differ, 3 shuffled full runs green); unit tests pass with PostgreSQL stopped.
- Slip: my first seed-capture script used `-q`, which hides the seed header; re-checked ordering explicitly with `--collect-only` per seed.

- TASK-02.08 CI on main: run 45824482568 SUCCESS (281 passed, random seed 2021584766). PHASE-02 done.
- **TASK-03.01 COMPLETED**: `app/core/passwords.py` (PasswordHasher: Argon2id m=19 MiB t=2 p=1, verify_and_update → rehash on login, NFKC, dummy_verify, *_async via worker thread; password_policy_violations / validate_password → 422 PASSWORD_POLICY with field errors). ADR-021. Measured ≈53 ms per hash (library default ≈116 ms). 308 tests passed.
- Library default checked before use: pwdlib's Argon2 defaults to 64 MiB/t=3/p=4, so parameters are explicit.
- Pitfall found and fixed: `\uXXXX` escapes I write are decoded into literal characters by the editing tools, which put invisible combining accents and full-width look-alikes into test source (ruff RUF001 flagged them; mypy crashed once on that file). Look-alikes are now real `\u` escapes, written via a script that builds the backslash with chr(92). Added a guard that the Unicode test inputs truly differ, so the test can't pass trivially.
- My bug: `await` inside a generator expression made an async generator; caught by mypy and the test.

- TASK-03.01 CI on main: run 45826910200 SUCCESS (308 passed, seed 3523280490).
- **TASK-03.02 COMPLETED**: `app/core/tokens.py` (AccessTokenService: HS256 pinned, required claims sub/iat/exp/jti/typ/iss/aud, typ must be "access", key derived from the JWT secret, 30 s leeway, injectable clock; TokenExpiredError / InvalidTokenError → 401), `app.state.access_tokens`. pyjwt 2.15.1. 338 tests passed.
- Attack-shaped tests: tampering, foreign secret, raw secret, alg=none, correctly signed HS512, and validly signed tokens with one wrong claim each (built with the private key on purpose, plus a guard test that the base payload is valid). Mutation: disabling the typ check lets a refresh-typed token in; test fails as intended.
- My test bugs: hand-built JWT segment serialised datetimes (fixed: epoch ints); PyJWT's HS512 short-key warning is expected in the forgery test (suppressed there only).

- TASK-03.02 CI on main: run 45828110749 SUCCESS (338 passed, seed 1709187362).

## Session 2 — 2026-11-27

**Phase:** PHASE-03 (Auth & multi-tenancy).

- Repo check at start: working tree clean; "changed on disk" notices were stale (branch switches), nothing pending from the user.
- **TASK-03.03 COMPLETED**: refresh-token primitives (`app/core/refresh_tokens.py`), cookie helper (`app/api/auth_cookies.py`), `RefreshTokenRepository` (FOR UPDATE lookup, family revocation), `SessionService` (start / rotate / end / end_all_for_user). ADR-022: strict reuse detection, no grace period (SPA must single-flight refreshes). 357 tests passed; refresh tests green under 3 random seeds.
- Proofs: reuse revokes the newest token (checked from a fresh session); concurrent double use → exactly one success, then the family is revoked; other devices unaffected. Mutations: no reuse detection → 5 tests fail; removing the commit before the reuse error → 2 fail (the revocation would silently roll back).
- My test bug: the reuse-log test depended on another test having configured JSON logging (random order would make it flaky); it now configures logging itself.

- TASK-03.03 CI on main: run 45981051814 SUCCESS (357 passed, seed 154740891).
- **TASK-03.04 COMPLETED**: auth router (register, login, refresh, logout, me, update me, change password), `AuthService`, `CurrentUser` (Bearer via HTTPBearer, so Swagger shows "Authorize"; re-checks the user is active on every request), user/organization repositories, email-validator 2.4.0 (EmailStr without DNS lookups). API_SPECIFICATION auth section updated with the final error codes. 391 tests passed.
- Proofs: 3 concurrent identical registrations → 201/409/409 with nothing left behind; mutations: without the dummy verify an unknown email answered in 12.8 ms vs 56.8 ms (test fails); without the is_active check a deactivated account logged in (test fails). Real uvicorn + curl cookie jar: HttpOnly cookie, path /api/v1/auth, sent to /auth/me but not /health/live; test account removed from the dev DB afterwards.
- Fixed from the manual run: slugs like "manual-check-s-workspace" (apostrophe became a hyphen); apostrophes are now dropped; slugify unit tests added.
- Slips: (1) a no-echo check used the password "short", which appears in the error type "password_too_short" (now a distinctive value); (2) PowerShell 5.1 stripped quotes from inline JSON passed to curl.exe (now sent from a file); (3) the edit tool again decoded a ’ escape into the literal character (rewritten via chr(92)).
- Known limitation (recorded): a failed refresh does not clear the cookie, because error responses are built by the exception handler; the client then goes to login, which overwrites it.

- TASK-03.04 CI on main: run 45983104540 SUCCESS (391 passed, seed 1293718171).
- **TASK-03.05 COMPLETED**: `app/dependencies/orgs.py` (OrgContext, OrgContextDep, require_role, AdminContext, OwnerContext; 404 ORGANIZATION_NOT_FOUND for non-members and unknown orgs alike), `OrganizationRepository.get_membership`, user_id/organization_id bound to request logs and removed by the middleware afterwards. 410 tests passed; org tests green under 3 seeds.
- Key insight from mutation testing: a membership lookup that drops the organization filter passed the whole role matrix and failed only the cross-tenant tests. TASK-03.08 must make cross-tenant cases mandatory for every org-scoped route.
- Slip (recurring): section-divider comments over 100 chars; keep them short from now on.

- TASK-03.05 CI on main: run 45984278491 SUCCESS (410 passed, seed 3735068912).
- **TASK-03.06 COMPLETED**: organizations router + OrganizationService (create/list/get/rename; list/add/re-role/remove members), OrgContext moved to `app/core/tenancy.py` (broke a services↔dependencies import cycle), org creation shared with registration. Per-organization row lock + re-read of actor/target roles for every membership change. ADR-020 cascade verified by test. 446 tests passed.
- **Important lesson**: the first race tests (asyncio.gather) and the first stale-role test PASSED with the lock removed / with the stale role trusted. Requests did not overlap at the critical point, and the stale role was refreshed by the org check. Rewrote them with deterministic hooks (Barrier after count_owners; demotion injected inside lock). Now both mutations fail 3/3 runs. Documented in docs/testing/README.md: prove every concurrency test with a mutation.
- My bugs: (1) `(await ... for ...)` async generator again, in a test helper (mypy flagged it); (2) long section dividers again.
- Plan change vs session-1 note: lock the organization row (one mutex per org) instead of the owners' membership rows; simpler and covers the actor-role re-check.

- **Decision (project owner, 2026-11-27): ADR-020 confirmed final**: removing a member keeps deleting their private conversations in that organization. No code change; DECISIONS.md, tracker and docs updated.

- **TASK-03.07 COMPLETED**: `app/core/rate_limit.py` (sliding-window log in one Lua script: Redis `TIME` clock, rejections not recorded, keys hold sha256 of the identity), `app/dependencies/rate_limit.py` (`RateLimitGuard` on app.state; fails closed with 503 `RATE_LIMIT_UNAVAILABLE`), `RateLimitSettings` (`CORTEX_RATE_LIMIT__*`; deployed envs require it enabled), Redis client on app.state (0.5 s timeouts, closed on shutdown). Register 5/h/IP; login 10/min/IP and 5/min/account (email lower-cased and trimmed). Test settings give each test its own key prefix and very high limits. 472 tests passed.
- Proofs: 30 concurrent hits against a limit of 5 → exactly 5 allowed; a non-atomic check-then-add mutant fails that test 3/3. Seven more mutants killed (off-by-one, no normalization, fail-open default, limits removed, raw identity in key, recording rejections).
- Lesson: the "rejections are not recorded" test first passed against a mutant that recorded them, because the key's TTL (refreshed only on allowed requests) expired the evidence. The rewritten test keeps the key alive with a later allowed request.
- Slips: `model_copy` does not validate, so a test passed a plain str where a SecretStr was expected; `python` is not on PATH in Git Bash (use `uv run python`).

- TASK-03.07 CI on main: run 45990382917 SUCCESS (472 passed, seed 3419635856).
- **TASK-03.08 COMPLETED**: `tests/integration/tenancy.py` (two-tenant `World`, `ISOLATION_CASES`, `NOT_TENANT_SCOPED` with reasons, whole-database `snapshot`) and `tests/integration/test_tenant_isolation.py`. Every API operation must be classified; each org-scoped route is probed by B's owner, admin and member with A's org id (404 identical to an unknown org, database unchanged), by B's owner with B's org id and A's resource ids (404 identical to an unknown id), and positively by A's owner. 489 tests passed.
- Proofs: six mutants, all killed by the intended test (membership ignoring org, member target in any org, side effect before the 404, differently worded foreign 404, deleted registry case, new unregistered route).
- Surprise: FastAPI 0.165 no longer flattens included routers into `app.routes` (lazy private `_IncludedRouter` nodes), so my first registry test found zero routes and called every entry stale. Routes now come from the OpenAPI schema, a test forbids `include_in_schema=False` under app/, and the registry test asserts it found routes at all.
- Slip: a sync test used the async `api_app` fixture (pytest refuses); made it async.

- TASK-03.08 CI on main: run 45991457906 SUCCESS (489 passed, seed 4270192420).
- **TASK-03.09 COMPLETED → PHASE-03 COMPLETED (9/9)**: `docs/architecture/security-model.md`. Each control links its code; every constant, test name, file link and planned-task owner was checked against the repository. ARCHITECTURE.md §6–7 brought up to date (isolation suite now 404-only; JWT claims include iss/aud).
- Found while verifying: (1) every refresh rotation issues a fresh 14-day expiry, so an active session never ends on its own (G-2, accepted, revisit in TASK-15.01); (2) `cors_origins` is validated but no CORS middleware is wired (G-6; safe, browsers refuse cross-origin calls, until TASK-15.03).
- Slip caught before commit: the first draft cited TASK-11.05 as the owner of a general per-user limit; that task only covers the ask endpoint.

- TASK-03.09 CI on main: run 45992460921 SUCCESS (489 passed, seed 1598040626). **PHASE-03 complete and green.**
- **TASK-04.01 COMPLETED** (Phase 4 started): `app/storage/` with the `StorageBackend` protocol, `LocalStorage`, `S3Storage` and `create_storage`. Dependencies added (approved in TECH_STACK): boto3 1.44.12; dev: moto 5.2.6 with its server, types-boto3[s3]. 562 passed, 1 skipped.
- S3 tests use moto's **server** over real HTTP (in-process, no Docker), so presigned URLs are actually fetched: forced `attachment`, tampered URL → 403.
- Bug found by the tests: when a read stopped early (over its limit) or an upload failed mid-stream, the async generator holding the file/HTTP response was abandoned, not closed; on Windows the open file surfaced as a ResourceWarning error. Fixed with `aclosing` in `read_all` and around upload streams (`as_chunks` also closes its source); the protocol now returns `AsyncGenerator` so callers can close it.
- Test design: the local backend's second wall (resolved path inside root) is tested with key validation switched off, because the symlink test cannot run on this Windows machine (no Developer Mode); it runs on Linux CI. `C:/x` escapes only on Windows, so it is tested at the key-validation wall, not the cross-platform second-wall test.
- 12 mutants, all killed. The outage test uses a one-attempt client (Windows needs ~2 s to refuse each connection; with production retries it took 33 s).
- Decision: storage is not put on `app.state` until the upload endpoint needs it (04.03–04.05).

- TASK-04.01 CI on main: run 45997758838 SUCCESS (563 passed, **0 skipped**: the symlink-escape test ran on Linux and passed).
- **TASK-04.02 COMPLETED**: knowledge bases API (`app/api/v1/knowledge_bases.py`, service, repository, schemas). Embedding profile taken from settings (`EmbeddingSettings.profile`) and fixed per KB. Stats for a page come from one grouped query. Soft delete is one conditional UPDATE (concurrent deletes → 202 + 404). 616 passed, 1 skipped.
- **The isolation framework paid off twice**: (1) its positive controls caught three routes answering 500 to the legitimate owner (`Result.tuples()` is deprecated in SQLAlchemy 2.1 and warnings are errors); (2) the mutation "read ignores the organization" was caught *only* by its foreign-resource probes.
- Test refactor: `Api`, `team`, `code` moved to `tests/integration/api_helpers.py`; the `api` fixture now lives in `tests/integration/conftest.py` (importing a fixture by name clashed with test parameters, ruff F811).
- 10 mutants, all killed. With the overlap check removed, the database CHECK still refused the row (tests fail on the resulting 500 instead of a 422): defence in depth works, and the API check gives the better error.
- Slips: mypy flagged `**dict[str, int]` possibly filling the `who` parameter (made keyword-only, widened the test type).

- TASK-04.02 CI on main: run 46001596528 SUCCESS (617 passed, seed 3012620986).
- **TASK-04.03 COMPLETED**: `app/uploads/` (receive, detect, filenames). Dependency added: python-multipart 0.0.34 (FastAPI's own multipart library, now used directly; TECH_STACK updated). ADR-023 records why uploads bypass `UploadFile` (it buffers the whole body before the route runs). 704 passed, 1 skipped.
- Proofs that limits act on arrival: a declared over-limit Content-Length is refused with 0 body chunks read; a chunked 64 MiB body is refused after at most 18 of 1024 chunks; a lying Content-Length and an endless multipart epilogue are capped the same way.
- Found while testing: tabs/newlines in filenames were deleted rather than turned into spaces (fixed); `zipfile` silently resets the encryption flag when writing (the fixture now patches the central directory); planning mutants showed the overall body cap had no test (the epilogue test added). 13 mutants, all killed.
- Choices recorded in ADR-023: no libmagic; text must be UTF-8 (Latin-1 refused with reason `not_utf8_text`); a `%PDF-` polyglot is a PDF (always downloaded as an attachment); ZIP limits use declared sizes, so the Phase 6 DOCX parser must cap real decompressed bytes.

- TASK-04.03 CI on main: run 46003011982 SUCCESS (705 passed, seed 3098399817).
- **TASK-04.04 COMPLETED**: `DocumentService.add` (pre-check → store → insert under `FOR SHARE`), `DocumentRepository.find_active_by_hash`, `get_active(for_share=True)`. Scope note: the processing job and the route are 04.05; this task built the service they will call. 719 passed, 1 skipped.
- **Three real bugs, all found by the new integration tests:**
  1. `LocalStorage` put its temp file next to the destination (`.original.<uuid>.tmp`); with real ~130-character keys in a deep root the path exceeded Windows' 260-character limit. Temp files now go to `<root>/.tmp/<hex>.tmp`; regression test with a real key on both backends. (04.01's tests used short keys, so they could not see it.)
  2. `session.rollback()` expires every loaded object even with expire_on_commit off; reading `existing.id` afterwards triggered a lazy refresh → `MissingGreenlet`. Ids are now captured before the rollback.
  3. A cancellation landing while `put()` was finishing (anyio lets the worker thread complete, then raises) left an orphan object. `put()` now runs inside the shielded cleanup scope.
- Lesson (again): two mutants would have survived on outcome-only tests: skipping the pre-check (the unique index still answers 409 and the object is cleaned up) and dropping the `FOR SHARE` lock (same end state). Added a `put()` spy and a lock-ordering test (a soft delete with `lock_timeout` must be blocked during the insert). 9 mutants, all killed.

- TASK-04.04 CI on main: run 46005254821 SUCCESS (720 passed, seed 885848928).
- **TASK-04.05 COMPLETED**: upload endpoint (`app/api/v1/documents.py`) reading the raw request stream; document + `INGEST`/`QUEUED` job in one transaction; storage on `app.state.storage` (closed on shutdown); upload quota 30/hour per user (fails open). 741 passed, 1 skipped.
- **Bug found by the isolation framework's positive control (third time it has paid off):** the route's `OrgContext.user` is loaded in the request's session; `DocumentService` ended its read-only transactions with `rollback()`, which expired that User, so `ctx.user_id` later needed a lazy refresh → MissingGreenlet → 500 for the legitimate owner. 04.04's tests built the context in a separate session and could not see it. Rule now in the dev guide: end read-only transactions with `commit()`; `rollback()` only after a failure, and read what you need first.
- Fixed pre-emptively: `LocalStorage.__init__` created folders; with storage now built at app startup, the read-only container would have failed to start. Folders are now created on the first write (test: the factory touches no disk).
- Order of checks in the route is deliberate (membership → quota → KB exists → stream body → detect → dedup/store/insert): an unknown KB is refused with 0 body chunks read.
- Tests now run uploads in each test's tmp dir (`test_settings.storage.local_root`); verified no `.data/` appears in the repository. 7 mutants, all killed.

- TASK-04.05 CI on main: run 46006972621 SUCCESS (741 passed) **but 1 skipped on Linux**: the symlink-escape test. Cause: my 04.05 change made LocalStorage create its root lazily, so the test's `symlink_to` inside the not-yet-existing root raised FileNotFoundError, which its broad `except OSError` turned into "symlinks unavailable". Fixed: the test creates the root first, and only Windows may skip (elsewhere the error is raised). Lesson: a skip in CI is a failure to investigate, not a pass; compare the skip count with the previous run.

- Symlink-test fix on main: run 46007340808 SUCCESS (742 passed, **0 skipped**).
- **TASK-04.06 COMPLETED → PHASE-04 COMPLETED (6/6)**: document list/get/status/download. Correction to my previous note: delete and reprocess are TASK-05.05 (they need the cleanup worker), as PROJECT_PLAN says. 775 passed, 1 skipped (Windows symlink only).
- Design: "visible" = not DELETING, live KB, caller's org (one join). Search escapes LIKE wildcards; the cursor scope contains a hash of `q`, not the text (cursors are readable). Download reads the first chunk before the response starts, so a missing file is a clean 500 instead of a truncated 200.
- Test slips (mine, in expectations, not code): newest-first order in a search expectation; a filename containing a backslash, which sanitization rightly turns into a path separator. Also again a heredoc escape that put a real newline into an f-string; fixed with the editor (use the Edit tool for code containing escapes).
- 12 mutants, all killed; "lookup ignores the organization" is again caught only by the isolation framework.
- **Before Phase 5:** Docker Desktop still has ~2.8 GB RAM (B-02); worker + beat + Postgres + Redis + Qdrant need more. Raise to 6–8 GB (Settings → Resources) before TASK-05.06's compose services.

- TASK-04.06 CI on main: run 46009619814 SUCCESS (776 passed, 0 skipped). **PHASE-04 complete and green.**
- **TASK-05.01 COMPLETED** (Phase 5 started): `app/workers/celery_app.py`, `runtime.py`, `tasks.py`; `WorkerSettings`. Dependencies: celery[redis] 5.7.0 (approved in TECH_STACK); dev: celery-types (stubs). 789 passed, 1 skipped.
- **ADR-004 amended**: `asyncio.run()` per task would break the async pool from the second task on (connections belong to their loop). One `asyncio.Runner` per process instead; the mutation "asyncio.run per task" makes the reuse test fail, so the problem is proven, not theoretical.
- Per-process context is pid-checked (a forked child never uses its parent's pool; a child's shutdown never closes the parent's).
- Container check (acceptance "worker boots and logs JSON"): ran the rebuilt image with `celery … worker` on the compose network with the API's hardening; it consumed a ping sent from the host via Redis (db 1), created its context in the child process, logged JSON with task ids, and shut down warmly, disposing the pool. Test container removed.
- One mutant survived at first (task_id not unbound after a task); added a leak test. 8 mutants, all killed.
- Reminder: Docker RAM still ~2.8 GB (B-02); needed by TASK-05.06.

- TASK-05.01 CI on main: run 46011465487 SUCCESS (790 passed, 0 skipped).
- **TASK-05.02 COMPLETED**: `JobRepository` (every transition is one conditional UPDATE … RETURNING) and `JobService` (claim, heartbeat, succeed, fail, cancel). Fencing token = the `attempts` value returned by the claim (no schema change). Lease from the database clock. Document status moves with INGEST jobs in the same transaction, never over DELETING. 813 passed, 1 skipped.
- Proof of the claim's atomicity: 32 concurrent claimers over 8 jobs; a read-then-write mutant fails 5/5 runs **without** any artificial delay (I first ran it with a 50 ms pause in the mutant, then checked my sed had not removed it and reran properly without).
- Slips: a draft block left in `fail()` (caught on re-read before testing); a meaningless test (empty-table check) removed; forgot to re-run the formatter after a test edit (the check caught it).

- TASK-05.02 CI on main: run 46013589362 SUCCESS (814 passed, 0 skipped).
- **Project owner (2026-11-28): "don't trouble the storage or RAM."** Standing rule from now on: targeted test runs while iterating, one full check per task, mutation runs on the relevant test files only, no Docker builds or extra containers unless a task needs them (and remove any I start), small temp files, never delete user data unasked. With the owner's approval, pruned unused Docker build cache: 8.66 GB → 3.91 GB (4.75 GB freed); verified all 6 running containers (Cortex, yenta, analytics-prototype), 13 images and 8 volumes unchanged and Cortex DB tests still passing. Also: raising Docker Desktop's RAM (B-02) would take *more* of the PC's memory, so the remaining Phase 5 work is designed to be testable without permanent worker/beat containers.
- **TASK-05.03 COMPLETED**: `app/workers/base.py`: error types, `run_job`, `JobRun.heartbeat`, full-jitter backoff, `execute_job_task`. 833 passed, 1 skipped.
- Mutation lesson: deleting the "lost job" branch did not corrupt data (05.02's fencing refused the write) but would have logged a normal lease loss as an unexpected error with a traceback (false alarms). Added a log assertion; 9 mutants, all killed.

- TASK-05.03 CI on main: run 46144699474 SUCCESS (834 passed, 0 skipped).
- **TASK-05.04 COMPLETED**: post-commit enqueue (`app/workers/queue.py`, upload route), reconciler (`reconcile`, `cortex.reconcile_jobs`, beat schedule), ingest placeholder. 849 passed, 1 skipped.
- **Decision (documented, reversible; superseded by TASK-06.06):** until the Phase 6 pipeline exists the ingest task fails documents with `PROCESSING_NOT_AVAILABLE` instead of pretending to succeed; TASK-05.05's reprocess endpoint will re-run them.
- **Resource findings (owner's rule):** API tests would have pushed every upload's job into the dev Redis → in-memory `RecordingJobQueue` in the test app. Real-broker tests left Celery routing keys (`_kombu.binding*.cortex-test-*`): 88 had accumulated since 05.01 → cleanup by pattern, leftovers deleted (only `cortex-test-*`; the real `cortex` queue's 3 keys kept), 0 after a full run. Beat ticks expire after one interval so they cannot pile up while no worker runs.
- Concurrency lesson, third time: the gather-based "two reconcilers" test passed with locking removed. Rewritten deterministically (A holds its row locks while B runs); now the mutation fails. 10 mutants, all killed.
- Slip: a heredoc with nested quotes failed in bash before running anything; switched to writing edit scripts with the Write tool.

- TASK-05.04 CI on main: run 46147882778 SUCCESS (850 passed, 0 skipped).
- **TASK-05.05 COMPLETED**: reprocess and delete (service, routes, isolation cases), KB delete cascade, `cortex.delete_document` (file then rows, fenced), empty deleted KBs removed (by the last delete, or the reconciler). DELETE jobs are claimable on DELETING documents (INGEST still not). `JobRun.mark_removed_with_document()` reports success when the work deleted its own job row by cascade. 873 passed, 1 skipped.
- Concurrency lesson, fourth time: the document row lock survived mutation with the gather-based test. Worked out what it really protects (a reprocess slipping between the delete's cancel and its DELETE-job insert → the delete would fail on the one-active-job index), and wrote a deterministic test for exactly that interleaving.
- **Incident (handled):** that new test waited without a timeout, so one mutant hung the mutation run. I stopped the run, detected the still-applied mutant by checking each mutant's original text, restored it by hand (verified: 0 mutated files), dropped the scratch database the interrupted run left (`cortex_modeltest_…`), made the wait bounded and reran all 13 mutants with output to a file (the earlier `| awk` pipe had buffered everything). Afterwards: no leftover databases, 0 Redis test keys.
- Resource rule kept: targeted runs, one full check, no Docker builds or containers.

- TASK-05.05 CI on main: run 46151219105 SUCCESS (874 passed, 0 skipped).
- **TASK-05.06 COMPLETED → PHASE-05 COMPLETED (6/6)**: compose `worker` and `beat` (opt-in `workers` profile, memory limits, hardening via a shared `x-backend` anchor), `dev workers up|down|logs`, compose config tests. 886 passed, 1 skipped.
- Docker check (owner's RAM rule: brief, measured, removed): first start **crash-looped** because I had put `--quiet` after the subcommand (it is a top-level celery option); stopped immediately, verified the right position with celery's own parser, fixed compose, test and the 05.01 guide command. Second start: worker ran 3 tasks (my ping, the ping queued during the failed start, the first reconcile tick), 0 errors; **worker 116 MiB, beat 76 MiB**; warm shutdown, exit 0, no OOM; containers removed; Redis clean; no dangling image; build cache +0.63 GB from the one rebuild.
- Also found: the containerised API lacked a compose-network broker URL (would have enqueued to its own 127.0.0.1); now set for every backend container.
- B-02 re-assessed: not a blocker; the stack is sized to fit the existing ~2.8 GB rather than asking the owner for more RAM. Re-measure in Phase 7 (embedding model).

- TASK-05.06 CI on main: run 46152412836 SUCCESS (887 passed, 0 skipped). **PHASE-05 complete and green.**
- **TASK-06.01 COMPLETED** (Phase 6 started): `ParsedDocument` of `TextBlock`s (page and/or heading path: one shape for paged and structured formats), `Parser` protocol, `ExtractionError`; `PdfParser`. Dependency: `pypdf[crypto]` 7.2.0 (crypto because AES PDFs with an empty password are common and `cryptography` was dev-only). 906 passed, 1 skipped.
- Fixture PDFs are generated in the tests with pypdf (no binary fixtures). My first fixture font had no `/Encoding`, so "é" came out as U+FFFD; real PDFs declare one (WinAnsi), fixed in the fixture, not the parser.
- Mutation result worth keeping: `file.seek(0)` survived because pypdf seeks by itself; removed as redundant (the start-of-file test stays as a protocol contract for the next parsers).
- **Question to raise before TASK-06.03:** PROJECT_PLAN expects TXT/MD in UTF-16 and cp1252, but intake (04.03, ADR-023) refuses non-UTF-8 text. Either widen intake (charset-normalizer, already a dependency) or keep UTF-8 only and drop that part of 06.03: the owner should decide.

- TASK-06.01 CI on main: run 46153525302 SUCCESS (907 passed, 0 skipped).
- **TASK-06.02 COMPLETED**: `archive.py` (LimitedReader) + `docx.py` (streaming DocxParser). Decision: standard library instead of python-docx (memory: python-docx loads everything incl. images; also gives the real decompressed-bytes cap ADR-023 asked for; no new dependency). 927 passed, 1 skipped.
- Measured instead of assumed: peak memory 5.8 MiB for 50,000 paragraphs with each finished element discarded vs 22.6 MiB keeping the tree; the zip-bomb test (20 MB XML in < 200 KB) stays under 8 MiB. The "never clear" mutant survived until that memory test was added; 11 mutants, all killed.
- Test slip: one expectation forgot that a heading-only section is its own block (the parser was right, consistent with the "headings are never dropped" rule).

- TASK-06.02 CI on main: run 46155765003 SUCCESS (928 passed, 0 skipped).
- **Owner's decision (2026-11-28): accept UTF-8 + UTF-16 with BOM** (my recommendation; legacy 8-bit encodings stay refused). Recorded as an ADR-023 amendment and in PROJECT_PLAN's 06.03 row.
- **TASK-06.03 COMPLETED**: `text.py` (PlainTextParser, MarkdownParser), intake accepts UTF-16 with BOM through the shared `text_encoding` rule. 956 passed, 1 skipped.
- Mutation lessons: (1) my first fence test could not tell a wrong-character closer apart (no heading-like line after it) → reordered; (2) the mutant then still "survived" because it was **equivalent**: the "only the fence character on the line" rule already excludes the other character, so the separate check was redundant and is removed. 12 mutants killed.

- TASK-06.03 CI on main: run 46156803276 SUCCESS (957 passed, 0 skipped).
- **TASK-06.04 COMPLETED**: `offsets.py` (segment-based OffsetMap: small even for large texts, ChainedMap through the stages) and `clean.py` (four stages + header/footer removal, code fences untouched). 1392 passed, 1 skipped (436 cleaner tests incl. 400 seeded property cases).
- Bugs/flaws found and fixed: (1) U+2028/U+2029 are category Zl/Zp, not Cc/Cf, so they were never matched; (2) my first header/footer tests used 4-line pages differing only in digits, which the digit-insensitive key rightly treats as repeated: rewritten realistically; (3) two mutants survived because tests did not test what they claimed (digit before the hyphen; 60 % share masked by the 3-page minimum): cases added, 16/16 killed.
- Resource note: the invisible-character scan at import went from 0.6 s to 0.03 s by scanning only planes 0, 1 and 14 (a test proves it equals the full scan).
- Recurring tool pitfall: the editor and heredocs decode `\u` escapes into literal invisible characters; the test file was swept so it contains none (all written as escapes via `chr(92)`).

- **Owner's decision (2026-11-28): approximate token counting for now** (ADR-024); the exact tokenizer arrives with the embedding model in Phase 7.
- **TASK-06.05 COMPLETED**: `tokens.py` (TokenCounter protocol, ApproximateTokenCounter) and `chunker.py` (sections → paragraphs → sentences → word windows → character cuts; greedy packing with paragraph back-off; whole-sentence overlap). New setting `embeddings.max_input_tokens` (512). 1722 passed, 1 skipped (330 chunker tests incl. 300 seeded property cases).
- Mutation lessons: 4 survivors at first: the half-full back-off rule was unreachable with a one-sentence paragraph (back-off never considers the first piece alone), plus missing tests for a fitting code block, sentence-end cuts and exact counter values. 19/20 killed; the last is equivalent (documented in the tracker).
- Tool pitfall: Python's `write_text` on Windows writes CRLF; the mutation script now restores files with `write_bytes`.
- Deferred by design: chunk offsets in the *original* text (no schema column); the cleaned blocks' offset maps can provide them when citations are built.

- TASK-06.05 CI on main: run 46159355126 SUCCESS (1723 passed, 0 skipped).
- **TASK-06.06 COMPLETED**: the ingest task is real (the `PROCESSING_NOT_AVAILABLE` placeholder of TASK-05.04 is gone). `pipeline.py` (extract/chunk, pure), `ChunkRepository.replace`, `JobRun.held_transaction` (fenced lease renewal that keeps the job row locked until commit, so a cancel or re-claim waits instead of racing). The stored file is checked against the upload's SHA-256 (`FILE_CHANGED`) and read with a size cap. 1741 passed, 1 skipped (20 new integration tests).
- Mutation run: 16/16 killed. One was killed only by the run's own timeout: my fake endless storage never awaited, so the test's wait_for could not cancel it. Checked: no stray process, no temp file left; the fake now awaits, stops at 64 MiB, and the test asserts reading stopped at the limit.
- Note: in the containers /tmp is tmpfs, so the spooled download (over 4 MiB) uses memory there; within limits for 25 MiB uploads. Re-measure worker RAM with real documents in Phase 7 as planned.

- TASK-06.06 CI on main: run 46163239236 SUCCESS (1742 passed, 0 skipped).
- **TASK-06.07 COMPLETED; PHASE 6 COMPLETE (M6: chunks in PG).** Cooperative extraction limits (ADR-025): `ExtractionBudget` passed to every parser; pages checked before extraction, characters while producing text, deadline between units and after cleaning; permanent `TOO_MANY_PAGES` / `TEXT_TOO_LONG` / `EXTRACTION_TIMEOUT`. Settings: `ingestion.*`, validated against the lease and soft limit. 1769 passed, 1 skipped.
- **Pre-existing bug found and fixed**: Celery's soft time limit is raised by a signal handler; when it strikes while the loop waits (almost always during ingest) it escaped `runner.run`, leaving the job coroutine pending to resume in the *next* task. `run_async` now cancels the stranded work with a reason and `run_job` records `TIME_LIMIT_EXCEEDED` (ADR-004 amendment 2). Reproduced in a test with a selector that raises from `select()`.
- Mutation run: 24/24 killed after two tests were added (a PDF of failing pages must still hit the time limit; the job task's cancellation must be cleared).

- TASK-06.07 CI on main: run 46164977123 SUCCESS (1770 passed, 0 skipped).
- **Owner's decision (2026-11-28): install fastembed and measure** (shown first: ~60 MB of wheels, 67 MB model, RAM estimate).
- **TASK-07.01 COMPLETED**: `EmbeddingProvider` + FastEmbedProvider / OpenAICompatibleProvider / FakeEmbedder, `TokenizerCounter`. 1821 passed, 1 skipped (52 new tests; the contract runs against the real model, cached in `model_cache/` and in CI).
- Measured: model loaded ~200 MiB RSS; the ONNX memory arena pushed peaks to 309-760 MiB (batch 4-32); off, 203-208 MiB at any batch for 15-20 % less speed → off by default. ~2 chunks/s per process here.
- **Measured and corrected**: ApproximateTokenCounter is 1.2-1.9x for English but **0.70x for German compounds** (it can undercount; ADR-024 amended). The ingest worker should use the exact counter once it loads the model (TASK-07.05); re-chunk documents processed before.
- Dropped respx: httpx.MockTransport covers the HTTP tests.
- Mutation: 22/24 killed, 2 equivalent (one was dead code, removed).

- TASK-07.01 CI on main: run 46167179711 SUCCESS (1822 passed, 0 skipped; model cache created).
- **TASK-07.02 COMPLETED**: `profiles.py` (EmbeddingProfile, collection names, ProfileRegistry, configuration checks); worker refuses to start on a dimension mismatch; ingest refuses KBs pinned to another profile. 1839 passed, 1 skipped; mutations 12/12.
- Found: Celery's `Signal.send` catches `Exception` from handlers (logs and continues), so a startup check must raise `SystemExit` to actually stop the worker (tested).
- Kept the profile name format (no provider in the name) so stored KB rows stay valid; documented in ADR-008's implementation note.

- TASK-07.02 CI on main: run 46168285839 SUCCESS (1840 passed, 0 skipped; model cache restored).
- **Owner's decision (2026-11-28): Qdrant via httpx + REST, not qdrant-client** (measured: client import +79 MiB RSS per process; ADR-027). qdrant-client was installed for the measurement and removed again (lock file unchanged).
- **TASK-07.03 COMPLETED**: `app/rag/index/vector_index.py`. 1872 passed, 1 skipped (33 integration tests against Qdrant 1.20.2). Mutations 27/27 after adding tests for 5 survivors (one test claimed to cover connection errors but timed out instead on Windows).
- Qdrant left clean after every test and mutation run (no collections).

- TASK-07.03 CI on main: run 46170289168 SUCCESS.
- **TASK-07.04 COMPLETED**: `sparse.py` (Bm25Encoder, FakeSparseEncoder); SparseVector moved to `embeddings/base.py`. 1899 passed, 1 skipped; mutations 13/13 after 3 tests added (empty input must not load the model; wrong vector count; case-insensitivity).
- Measured BM25 first (owner's rule): < 1 MB files, +5 MiB, 0.6 s for 500 long texts. CI model cache key changed so BM25 is cached too (first run will re-download both models once).

- TASK-07.04 CI on main: run 46171521458 SUCCESS (1900 passed; model cache rebuilt with BM25).
- **TASK-07.05 COMPLETED**: ingest now embeds (exact tokenizer, dense + BM25), indexes (upsert, stale tail removed) and finalizes (indexed_at, usage event) under the job's fence; delete purges vectors first. Mutations 18/18 after two tests added.
- **Container measurement (the promised check)**: at 512 MiB the worker's task process was OOM-killed (signal 9) while embedding. Proper peaks (VmHWM, cgroup memory.peak) inside the image: model 340 MB; 432 / 542 / ~570 MB at batch 4 / 8 / 32; MALLOC_ARENA_MAX=2 no help. **My TASK-07.01 figures were wrong** (sampled after calls, not peaks): ADR-026 corrected.
- **Owner's decision (ADR-029)**: 768 MiB worker, local batch 4. Verified: 30-page PDF READY in 116 s, peak 482 MiB; the killed document recovered on its own and succeeded on attempt 3.
- Left behind on purpose: two throwaway RAM-check accounts/documents in the local dev DB and the dev collection; the `cortex_model_cache` volume (68 MB). Docker build cache 5.7 GB (1.6 GB reclaimable) — ask before pruning.

- TASK-07.05 CI on main: run 46176603796 SUCCESS (1911 passed; Docker image OK).
- **TASK-07.06 COMPLETED**: `app/workers/consistency.py` + `cortex.reconcile_index` beat task (ADR-030). 1930 passed, 1 skipped (20 integration tests against the real Qdrant); mutations all killed but one equivalent.
- Found: Qdrant facets keep values with count 0 after deletion (verified on a scratch collection, now filtered). Two weak tests of mine fixed (shared point ids across orgs; an org never checked).

- TASK-07.06 CI on main: run 46229217868 SUCCESS (1931 passed; Docker image OK).
- **TASK-07.07 COMPLETED; PHASE 7 COMPLETE (M7: documents READY end-to-end)** (TASK-07.08 reindex is a stretch, not started). `backend/benchmarks/ingestion.py` + `docs/testing/ingestion-benchmark.md`: worker image ~1.05 chunks/s, peak ~460 MiB; 2 threads 1.67 chunks/s at the same memory; embedding ~95 % of the time.
- Kept the default at 1 ONNX thread (the owner's laptop); 2 threads documented as the first knob.

- TASK-07.07 CI on main: run 46230350693 SUCCESS (1935 passed; Docker image OK).
- **TASK-08.01 COMPLETED**: `app/rag/retrieval/scope.py` (ADR-031). 1965 passed, 1 skipped (31 new tests incl. a random-data property (another organization's knowledge base never appears)). Mutations 13/15, 2 equivalent.
- Design point: an empty scope can never become a filter (a TenantScope without KB ids would mean the whole organization, deleted KBs included).

- TASK-08.01 CI on main: run 46231288774 SUCCESS (1966 passed; Docker image OK).
- **Owner's decision (2026-11-29, ADR-032)**: the API loads the query model on the first search; API container 512 MiB. Measured first: 110 → 347 MiB, 5.7 s to load, 13-29 ms per question.
- **TASK-08.02 COMPLETED**: `app/rag/retrieval/dense.py`; search services on `app.state`. 1991 passed, 1 skipped; 7 known questions → expected passage first. Mutations 11/11 after two tests added (embedding the trimmed question; a fresh-interpreter check that the API imports no embedding runtime).

- TASK-08.02 CI on main: run 46233182516 SUCCESS (1992 passed; Docker image OK).
- **TASK-08.03 COMPLETED**: `app/rag/retrieval/sparse.py`; BM25 encoder on `app.state` (lazy). 2005 passed, 1 skipped. Mutations 9/9 (one equivalent guard removed instead).
- Measured to pick an honest acceptance case: bge-small handles codes like "E-4417" and short passages well (11/12 right); it fails on numeric identifiers in long near-identical passages (4/10), where BM25 gets 10/10. The test asserts the aggregate, not exact dense ranks.

- TASK-08.03 CI on main: run 46234128165 SUCCESS (2006 passed; Docker image OK).
- **TASK-08.04 COMPLETED**: `app/rag/retrieval/hydrate.py` — the last authorization check, in PostgreSQL. 2019 passed, 1 skipped (14 new tests, incl. a forged hit and a forged scope). Mutations: the three organization conditions are deliberately redundant (each survives alone; all three removed is killed).

- TASK-08.04 CI on main: run 46235111114 SUCCESS (2020 passed; Docker image OK).
- **TASK-08.05 COMPLETED; PHASE 8 COMPLETE.** `POST /orgs/{org_id}/search`; 2040 passed, 1 skipped. Container verified: API 139 → 410 MiB peak (limit 512), first search 5.2 s, then 15-48 ms.
- Fixed in tests: the API fixture now closes the vector index client (unclosed sockets appeared once a test searched through the API).
- **Design flaw found (ADR-028, raised as P-6)**: Qdrant's IDF is computed over the whole shared collection, so organizations influence each other's BM25 ranking and scores (demonstrated in a scratch collection; seen in the dev collection, where my earlier RAM-check documents made "vacation" worthless and ranked Payroll above Vacation). Dense search and filtering are not affected; no foreign chunk can be returned.

- TASK-08.05 CI on main: run 46239501866 SUCCESS (2041 passed; Docker image OK).
- **Owner's decision P-6 (2026-11-29): option A, per-organization IDF** → ADR-033.
- **TASK-08.06 COMPLETED**: chunks store their BM25 term ids; the sparse retriever weights query terms with IDF over the search scope from PostgreSQL; the collection drops Qdrant's modifier (profile v2). The decisive test: another organization adds 50 documents, your keyword results stay identical to the last digit. 2051 passed, 1 skipped. Mutations caught that no test made IDF actually change a ranking — test added (13/14, 1 equivalent).
- Chose to derive N/df at query time from per-chunk term ids rather than keep counters (no drift). The dev v1 collection (throwaway test accounts only) is retired by the profile bump.

- TASK-08.06 CI on main: run 46242738946 SUCCESS (2052 passed; migration included).
- **TASK-09.01 COMPLETED**: `app/rag/retrieval/fusion.py` (weighted RRF, deterministic ties). 2264 passed, 1 skipped (213 new tests incl. 200 property cases); mutations 16/16 after two tests were sharpened (a tie test whose two rules agreed; the kept hit unasserted).

- TASK-09.01 CI on main: run 46244118826 SUCCESS (2265 passed).
- **Owner's decision (2026-11-29, ADR-034)**: reranker built, off by default. Measured first in the backend image: +~120 MiB; 30 full chunks ~10 s / 600-820 MiB; 10 chunks cut to ~250 tokens with 2 threads ~1 s / ~490 MiB.
- **TASK-09.02 COMPLETED**: `app/rag/retrieval/rerank.py`; 2276 passed, 1 skipped. Mutations 13/13 after two tests were added (arena setting; aclose).

- **TASK-09.03 COMPLETED**: `app/rag/retrieval/pipeline.py` (RetrievalConfig, RetrievalPipeline) behind `POST /orgs/{org_id}/search`: modes hybrid (default) / dense / sparse, every knob overridable per request, one ranked list with provenance and the effective config. Full run 2317 passed, 1 failed (the isolation registry still sent `mode: both`; fixed and rerun); 3 settings tests added after. Mutations 22/22 after one test was sharpened (candidates vs hits).
- Design points: reranking may be switched on per request only where `rag.rerank_enabled` allows it (422 `RERANK_DISABLED`), so a single request cannot push the API past its memory limit; unknown request fields are refused (old `top_k` clients get 422, not silent defaults).

- TASK-09.03 CI on main: run 46591675957 SUCCESS (2322 passed; Docker image OK).

- **TASK-09.04 COMPLETED; PHASE 9 COMPLETE.** `RetrievalTrace` (stage timings, counts, outcome) returned and logged by every search; Prometheus histograms per stage and per search, searches by outcome, dropped hits; `GET /metrics` with a bearer token, required in staging/production. prometheus-client 0.26 measured: 252 KB, no measurable RAM. Full run 2343 passed, 1 failed: the guard against routes hidden from the schema caught `/metrics` (it was hidden); now listed and classified as not tenant-scoped. Mutations 24/24 after one test was sharpened.
- Design points (ADR-035): metric labels never carry org, user or question; a refused scope counts as a failed search; requests rejected before retrieval (validation, rate limit, RERANK_DISABLED) are not counted.

- TASK-09.04 CI on main: run 46595221354 SUCCESS (2345 passed; Docker image OK).

- **TASK-10.01 COMPLETED**: `app/rag/llm/` (LLMProvider, OpenAICompatibleLLM with streaming, FakeLLM, create_llm); retry timing shared with the embeddings client (`app/core/retry.py`); `app.state.llm`; staging/production refuse the fake. 2400 passed, 1 skipped. Mutations 34/35 + 1 equivalent after three gaps were closed (max_tokens 0 now refused; a chunk after the finish chunk; non-length finish reasons).
- Design point (ADR-036): a stream is retried only before its first piece of text; after that a failure is reported, never silently restarted (the user would see words repeated). No vendor SDK, no respx (httpx MockTransport).

- TASK-10.01 CI on main: run 46604077741 SUCCESS (2401 passed; Docker image OK).

- **TASK-10.02 COMPLETED**: `app/rag/generation/context.py` (ContextBuilder: numbered `<source id="S1" ...>` blocks, kept whole within `rag.context_max_tokens`; look-alike tags and citation markers in document text and headers neutralised). 2637 passed, 1 skipped (237 new, incl. 200 random-context property cases). Mutations 28/29 + 1 equivalent after a six-way tie test and one whitespace rule replaced weaker versions.
- Design point (ADR-037): token budget estimated with the overestimating approximation (no tokenizer dependency; the chat model is configurable); no random per-request delimiter, so prompts stay deterministic for the snapshot tests of 10.03.
- Tooling note: the Write tool turns backslash-u escape sequences in file content into the literal characters, and heredocs mangle backslashes; build look-alike characters with `chr()` and edit backslash-heavy lines with the Edit tool.

- TASK-10.02 CI on main: run 46608025797 SUCCESS (2638 passed; Docker image OK).
- **TASK-10.03 COMPLETED**: `app/rag/generation/prompts.py` (`answer-v1`: grounding, `[S#]` citations, the exact not-found sentence, sources are data, never reveal the rules; the question neutralised like document text). Snapshot `tests/unit/snapshots/prompt_answer-v1.txt` reviewed before committing (one wording fix: the sources come after the rules, not above). 2645 passed, 1 skipped. Mutations 11/11.
- Design point (ADR-038): the not-found sentence stays in English whatever the question's language, so the generator can recognise it by exact match.

- TASK-10.03 CI on main: run 46609702226 SUCCESS (2646 passed; Docker image OK).

- **TASK-10.04 COMPLETED**: `app/rag/generation/answer.py` (citation mapper: only supplied labels survive, runs of markers normalised, citations capped to their columns; generator: no sources → not found without a model call, the model's not-found recognised, uncited answers flagged, an empty reply is a failure). 2879 passed, 1 skipped. Mutation testing found a real bug: removing a forged marker glued the next valid one to the word before ("B[S1]"); fixed by rewriting runs of adjacent markers as one unit.

- TASK-10.04 CI on main: run 46616306761 SUCCESS (2880 passed; Docker image OK).

- **TASK-10.05 COMPLETED**: `app/rag/generation/condense.py` (`condense-v1`, last 6 messages by default, delimited and neutralised history, a cleaned rewrite with fallback to the question as asked; no model call on the first turn). Snapshot reviewed. 2907 passed, 1 skipped. Mutations 25/26 + 1 redundant line removed.

- TASK-10.05 CI on main: run 46633327525 SUCCESS (2908 passed; Docker image OK).

- **TASK-10.06 COMPLETED**: `app/services/usage.py` (PriceTable with Decimal half-up rounding to the micro-dollar, dated-model matching, local providers free, unknown prices logged; usage_event / completion_event); `pricing.models` setting, empty by default; the worker's document-embedding event priced through it. 2945 passed, 1 skipped. Mutations 21/21.
- Decision for the owner to act on: set `CORTEX_PRICING__MODELS` from the chosen provider's current price list once B-03 is decided (until then paid calls are recorded at 0 with a warning).

- TASK-10.06 CI on main: run 46637406700 SUCCESS (2946 passed; Docker image OK).

- **TASK-10.07 BLOCKED (automated part done)**: seven injection fixtures; pipeline-level tests with a model scripted to obey the attacker; two answer-side filters added (images removed; verbatim system-prompt leaks withheld, new status `withheld`, ADR-042); `benchmarks/injection_manual.py` ready for a real model; `docs/testing/prompt-injection.md` with defences and residual risks. 2987 passed, 1 skipped. Mutations 14/14.
- **Not done**: the run against a real model (B-03). The tracker keeps 10.07 BLOCKED until its table is pasted into the testing doc.

- TASK-10.07 CI on main: run 47048997175 **FAILED** (1 of 2988): `test_ensuring_twice_or_concurrently_is_harmless`, unrelated to 10.07: Qdrant answered 500 to reading a collection a concurrent request was still creating. Fixed in its own commit (`ensure_collection` re-reads after short waits, about 1.5 s at most; 2 deterministic tests with a mock Qdrant; mutations 6/6).
- **TASK-11.01 COMPLETED**: conversations API (create, list by latest activity, read, rename, delete), private to their creator even from the org's owner and admins; 5 routes in the isolation registry. 3025 passed, 1 skipped (with the race fix). Mutations 13/14 + 1 redundant condition removed; the organization-filter survivor became a two-organization test.

- TASK-11.01 CI on main: run 47052098580 SUCCESS (3026 passed, with the race fix; Docker image OK).
- **Owner's decision (2026-12-03)**: answer outcome stored in two new message columns (`answer_status`, `no_valid_citations`) rather than in the trace JSON.
- **TASK-11.02 COMPLETED**: the ask endpoint (`app/services/ask.py`): question stored first, condense, retrieve, answer, store answer + citations + priced usage; FAILED answer and 503 `LLM_UNAVAILABLE` on model failure. Migration written by hand (the dev DB is one revision behind: run `scripts\dev.cmd migrate` to bring it up to date, two revisions now). 3052 passed, 1 skipped. Mutations 20/23 + 2 equivalent + 1 redundant line removed; 4 survivors became tests.

- TASK-11.02 CI on main: run 47057688617 SUCCESS (3053 passed; Docker image OK).

- **TASK-11.04 COMPLETED**: history endpoint (oldest first, paginated, citations, latency and cost per answer; three queries per page; private). 3061 passed, 1 skipped. Mutations 10/11 + 1 redundant line removed.

- TASK-11.04 CI on main: run 47060799371 SUCCESS (3062 passed; Docker image OK).

- **TASK-11.05 COMPLETED; PHASE 11 COMPLETE** (11.03 streaming is an optional stretch, not started): asking is limited to 10/min and 120/h per user (fails closed when Redis is down) and 200 messages per conversation, counted under a row lock so simultaneous questions cannot pass the cap. 3068 passed, 1 skipped (rerun after Docker Desktop had stopped mid-run; it could only restart once memory allowed: WSL reported ERROR_NO_SYSTEM_RESOURCES on this 5.9 GB machine). Mutations 9/9.

- TASK-11.05 CI on main: run 47803870164 SUCCESS (3069 passed; Docker image OK).
- Docker Desktop had stopped; restarting it failed at first with WSL `ERROR_NO_SYSTEM_RESOURCES` (5.9 GB RAM, ~1 GB free; WSL asks for half the RAM). It started on retry once memory allowed. The Cortex containers were stopped again after the backend tests to free memory (data kept).
- **B-01 resolved**: Node 26.13.1 / npm 11.20 installed by the owner.
- **TASK-12.01 COMPLETED**: `frontend/` scaffold (React 19, Vite 8, Tailwind 4, shadcn/ui, ESLint + Prettier, Vitest), Nginx image, CI job and image smoke test. TypeScript pinned ~6.0 (typescript-eslint); oxlint from the template replaced by ESLint (ADR-045). build / test / lint pass and each catches a planted fault. node_modules ~285 MB.

- TASK-12.01 CI on main: run 47806397069 SUCCESS (backend, frontend job and both images; the frontend image passed its smoke test: healthy, non-root, SPA routes, caching, headers).

- **TASK-12.02 COMPLETED**: frontend API layer (generated OpenAPI types with CI drift checks, ApiClient with single-flight refresh, ApiError, service modules, Vite /api proxy). 27 frontend tests; mutations 23/23. openapi-typescript runs via npx (its TypeScript 5 peer conflicts with the project's TypeScript 6) with --default-non-nullable false (ADR-046).

- TASK-12.02 CI on main: run 47808953779 SUCCESS (backend 3069 passed with the OpenAPI drift check; frontend 27 tests and the type drift check; images OK).
- **TASK-12.03 COMPLETED**: Zustand stores (auth with the token in memory, organization remembered per user, toasts) and the session flows, wired to the API client (`src/lib/api.ts`). 50 frontend tests; mutations 17/18 + 1 equivalent (ADR-047).

- TASK-12.03 CI on main: run 47810149274 SUCCESS (backend, frontend and images).

- **TASK-12.04 COMPLETED**: app shell (routes and guards, sidebar with organization switcher and account menu, phone sheet, toasts, error boundary, state components). 82 frontend tests; mutations 16/16. Checked in the browser against the real local API at desktop and phone widths (a throwaway account with an unshown random password, the dev database's other test accounts are kept); two problems found only there were fixed. The Cortex containers were started for the check and stopped again; the preview entries added to the yenta project's .claude/launch.json were removed.

- TASK-12.04 CI on main: run 47813785466 SUCCESS (backend, frontend and images).
- **TASK-12.05 COMPLETED**: sign-in and registration pages (`frontend/src/features/auth/`): the password policy mirrored from ADR-021, API errors placed next to their fields or above the form, a wrong password never revealing which field was wrong, rate limits with the retry time, an already-registered email offering sign-in. 112 frontend tests; mutations 23/24 + 1 equivalent. Checked in the browser against the real local API with a throwaway `@example.com` account (the API refuses `.test`). The Cortex containers were started for the check and stopped again; the preview entries added to the yenta project's .claude/launch.json were removed. No new ADR: the pages follow ADR-021 and ADR-047/048.

- TASK-12.05 CI on main: run 47815918283 SUCCESS (backend, frontend and images).
- **TASK-12.06 NEEDS_REVIEW**: dashboard (`frontend/src/features/dashboard/`): totals from each knowledge base's stats, documents by status, the 5 most recent conversations, loading / error / empty states, reload on organization switch without showing a late answer from the previous one. 143 frontend tests; mutations 24/25 + 1 equivalent. Checked in the browser against the real local API (the 12.05 throwaway account, given one knowledge base, one text file and one conversation) at desktop and phone widths; two layout problems found there were fixed. Containers and preview entries started for the check and removed again. **The usage snapshot is not built**: no usage endpoint before TASK-13.01. Awaiting the owner's decision.

- TASK-12.06 CI on main: run 47818619829 SUCCESS (backend, frontend and images).

- **Owner's decision (2026-12-07)**: keep TASK-12.06 open (IN_PROGRESS, now also depending on 13.01) until the usage snapshot can be built on TASK-13.01's analytics endpoint.

- **TASK-12.07 COMPLETED**: knowledge base list, detail page, create / edit / delete (`frontend/src/features/knowledge-bases/`), with a shared loading hook and form pieces (ADR-049); the dashboard moved onto them. 185 frontend tests; mutations 35/35 after one survivor became a test. Checked end to end in the browser against the real local API with the throwaway account: a refused overlap, a duplicate name refused by the API, create, edit with the chunking notice, delete by typed name, not found afterwards, phone width. A throwaway knowledge base "Contracts" was created and deleted again; the dev database keeps "Employee handbook" from the 12.06 check. Containers and preview entries started for the check and removed again.

- TASK-12.07 CI on main: run 47827719877 SUCCESS (backend, frontend and images).

- **TASK-12.08 COMPLETED**: upload with progress and the live document table (`frontend/src/features/documents/`; ADR-050: progress through XMLHttpRequest inside the API client). 238 frontend tests; mutations 35/35. Checked end to end in the browser against the real local API with a local Celery worker: a Markdown file uploaded and reached Ready with its passages, the PENDING holidays.txt from 12.06 processed too, a PNG refused before sending, a duplicate refused by the API, reprocess and delete, phone width. The dev database had to be upgraded by two additive migrations first (the worker failed on the missing `sparse_term_ids` column). The test document was deleted again; the dev database keeps "Employee handbook" with holidays.txt (now Ready). Containers, worker and preview entries started for the check and removed again.

- TASK-12.08 CI on main: run 48008936751 SUCCESS (backend, frontend and images).

- **TASK-12.09 COMPLETED**: chat (`frontend/src/features/chat/`; ADR-051: answers as plain text with citation chips and a source panel, history read whole, the first question asked on the start page). 324 frontend tests (86 for chat); mutations 40/41 + 1 equivalent. Checked end to end in the browser against the real local API, run through a scratch harness outside the repository whose scripted model cites its sources (the fake model cites nothing and there is no LLM key, B-03): ask → cited answer → source panel, a follow-up, a scripted model failure and Ask again, rename, delete, phone and desktop layouts. Four problems found there were fixed (phones could not reach the start view; a hidden label made the page scroll; failed answers showed a time; the panel now keeps its content while closing). The test conversation was deleted; the dev database keeps the 12.06 conversation. Containers and preview entries started for the check and removed again.

- TASK-12.09 CI on main: run 48013871186 SUCCESS (backend, frontend and images).

- **TASK-12.11 COMPLETED**: settings (`frontend/src/features/settings/`; ADR-052: controls follow the role while the API decides, the session is read again after membership changes, lowering one's own role and leaving ask first). 410 frontend tests (86 for settings); mutations 33/36 + 3 equivalent. Checked end to end in the browser against the real local API with the throwaway owner and a second throwaway account registered for the check: rename (and back), add with its refusals, role change, self-demotion refused for the last owner, the member's read-only view, leaving, the account name and a password change, phone width. One problem found there was fixed (member names cut short on phones). The second account stays in the dev database with its own workspace. Containers and preview entries started for the check and removed again.

- TASK-12.11 CI on main: run 48020285590 SUCCESS (backend, frontend and images).

- **TASK-13.01 COMPLETED**: analytics endpoints `usage`, `documents`, `retrieval` under `/orgs/{org_id}/analytics` (ADR-053: owners and admins, UTC-day ranges with defaults and a 366-day cap, computed on request with `percentile_cont`, cost from usage events, latency from answers). 20 integration tests plus tenant isolation for the three routes; backend 3094 passed, 1 skipped; mutations 35/35 after five survivors became tests. Checked in-process against the local dev database with the throwaway owner. The OpenAPI document and frontend types were regenerated. ADR-052's reference to the role rules was corrected. Containers started for the tests and stopped again.

- TASK-13.01 CI on main: run 48028906700 SUCCESS (backend, frontend and images).

- **TASK-12.10 COMPLETED**: analytics page (`frontend/src/features/analytics/`; ADR-054: hand-built HTML column charts in one series colour with a tooltip per day and a table view, periods of 7 / 30 / 90 UTC days in the address, the last figures kept dimmed while a period loads). 475 frontend tests (65 for analytics); mutations 37/39 + 2 equivalent after three survivors became tests. Checked in the browser against the real local API with the throwaway owner: real usage (23,792 tokens over 10 calls), the processed document's timings, empty question figures (the dev database has no chat messages), the 7-day period, desktop, phone and dark mode. Three problems found there were fixed (tooltip over a button, compact token counts in tooltips, model names breaking on phones). Containers and preview entries started for the check and removed again.

- TASK-12.10 CI on main: run 48240756194 SUCCESS (backend, frontend and images).

- **TASK-12.06 COMPLETED**: the dashboard's usage snapshot (owners and admins: the last 7 UTC days' cost, questions, tokens and AI calls from the analytics endpoints, loaded on its own with its own error and retry, linking to the analytics page; ADR-054 amendment). 482 frontend tests (38 for the dashboard); mutations 15/16 + 1 equivalent. Checked in the browser against the real local API with the throwaway owner (same figures as the analytics page, the link, desktop, phone, dark). Also fixed "1 passages indexed". Containers and preview entries started for the check and removed again.

- TASK-12.06 CI on main: run 48243699539 SUCCESS (backend, frontend and images).

- **TASK-12.12 COMPLETED**: frontend coverage measured and enforced (`npm run test:coverage`, run by CI; 80 % per file for services, stores and shared libraries and hooks; @vitest/coverage-v8 added as a dev dependency at Vitest's version). It found `services.ts` at 58 % of lines: a table test now checks every API call. Coverage of the included code 98.9 % statements / 95.5 % branches / 97.9 % functions / 99.4 % lines; stores 100 %. 514 frontend tests; mutations 9/9 after one survivor became a test. `lib/api.ts` lost a never-called placeholder. Playwright smoke tests (stretch) not done: first on the plan's cut list. **PHASE-12 COMPLETED** (M11: UI functional).

- TASK-12.12 CI on main: run 48252727322 SUCCESS (backend, frontend with the coverage step at the same figures, images).
- **TASK-13.02 COMPLETED**: Prometheus metrics (ADR-055). The API's `/metrics` now also has request time and status per route template, language model call time and tokens per configured model, and the job queue's depth read from the broker at each scrape (`cortex_queue_up 0` when it does not answer; the scrape still succeeds). The worker serves `cortex_task_seconds{task, outcome}` (a job task's outcome is the job's) on its own port when `worker.metrics_port` is set (compose: 9101, private, prefork summed through `PROMETHEUS_MULTIPROC_DIR` in its tmpfs). All names in API_SPECIFICATION (Operational). The live check found that FastAPI 0.165 records included routes without their `/api/v1` prefix; the label now puts the static prefix back. Backend 3142 passed, 1 skipped; mutations 27/29 (1 redundant line removed, 1 Linux-only). Live: the API run locally and read with curl; the worker's server checked in one process (no real worker: Linux containers only). **Found, not fixed:** JSON error logs include frame locals in every environment, which showed a failed login's password and the database password; proposed as its own task. Containers and the preview entry started for the checks and stopped again.

- TASK-13.02 CI on main: run 48261066217 SUCCESS (backend, frontend and images).
- **Error logs fixed (ADR-056)**: tracebacks in the JSON logs no longer include the frames' local variables, which had shown a failed login's password (inside the request body) and the database password (inside the driver's connection parameters) in every environment; redaction could not see them. Frames, type and message remain; the console format never had locals. 3 new tests (a direct log call in both formats, a request that fails while carrying a password); with the old renderer put back, all three JSON cases fail showing the password. Backend 3146 passed, 1 skipped. Containers started for the tests and stopped again.

- Error-log fix CI on main: run 48515626695 SUCCESS (backend, frontend and images).
- **TASK-13.04 COMPLETED**: demo data seed (`uv run python -m scripts.seed_demo`, ADR-057): one sample organization with a fixed id and 90 days of documents, processing runs, questions and usage events for the analytics pages; a second run changes nothing, `--refresh` recreates only that organization. Rows only (the owner was asked whether to also ingest real documents; the question was interrupted and the lighter option was taken). 12 new tests, one signing in through the real API and reading the three analytics endpoints; backend 3158 passed, 1 skipped; mutations 14/14. Run on the local dev database for the throwaway owner (4 s, 380 questions, 990 usage events; second run no change). Not looked at in the browser: the throwaway password could not be retrieved. Containers and preview entries started for the checks and stopped again. **PHASE-13 COMPLETED** (13.03 Grafana dashboards, a stretch, not started).

- TASK-13.04 CI on main: run 49231940748 SUCCESS (backend, frontend and images).

- **TASK-14.01 COMPLETED**: evaluation corpus (ADR-058): 10 documents, 451 PDF pages, PDF/DOCX/Markdown, all public domain or permissive, pinned in eval/manifest.json and rebuilt byte for byte by `uv run python -m scripts.eval_corpus`; files not committed (eval/corpus/ ignored). Downloads (9 MB) approved by the owner. 15 new tests; all 10 files through the app's detection and extraction; backend 3173 passed, 1 skipped; mutations 21/22 (survivor redundant, removed). Containers started for the full run and stopped. **PHASE-14 started (1/7).**

- TASK-14.01 CI on main: run 49250649525 SUCCESS (backend, frontend and image).

- **TASK-14.02 COMPLETED**: 50 evaluation questions (ADR-059) in eval/questions.jsonl, all five kinds, gold pages/sections with quoted evidence checked against Cortex's extracted text (`uv run python -m scripts.eval_questions`); `fact` numbers for alternative places and multi-hop parts. An independent agent review found 13 problems, all verified and fixed. Not yet reviewed by a person. 36 new tests; backend 3209 passed, 1 skipped; mutations 25/26 (2 equivalent; 1 gap now tested). Containers stopped.

- TASK-14.02 CI on main: run 49265914401 SUCCESS (backend, frontend and image).

- **TASK-14.03 COMPLETED**: retrieval evaluation (`uv run python -m scripts.eval_retrieval`, report docs/testing/retrieval-evaluation.md). Throwaway database and collections, real ingestion and pipeline. Hybrid R@5 0.869, R@10 0.952, MRR 0.735 at 91 ms p50; reranking the best 30 reaches R@10 1.000 at 3.7 s. Reranker scores separate unanswerable questions; dense cosine barely does. 14 new tests; backend 3223 passed, 1 skipped; mutations 15/15. A wrong p99 column in my first draft of the report was caught against the JSON and corrected. Containers stopped.

- TASK-14.03 CI on main: run 49514427714 SUCCESS (backend, frontend and image).

- **TASK-14.04 code done, run BLOCKED on B-03**: answer evaluation (`uv run python -m scripts.eval_answers`, ADR-060, docs/testing/answer-evaluation.md): citation precision, grounded answers, fact coverage, refusal rates, faithfulness by an LLM judge (`faithfulness-v1`, strict JSON, temperature 0). Correction to my earlier note: answers need the model too, so none of 14.04 can run without a key, not only faithfulness. Estimated full run: up to 100 calls, under $0.20 at the gpt-4o-mini example price (current prices not checked). Retrieval runner setup moved into shared `indexed_corpus` / `run_isolated` (tested). 24 new tests; backend 3246 passed, 1 skipped; mutations 19/19. Containers stopped.

- TASK-14.04 CI on main: run 49525705089 SUCCESS (backend, frontend and image).

- **TASK-14.05 COMPLETED**: API load test (`uv run python -m scripts.load_test`, ADR-061 httpx instead of Locust, report docs/testing/performance.md). Throwaway API process with the fake model and raised rate limits. 11,392 requests, 0 errors; one worker saturates at ~4 users (search ~22 req/s, ask ~14 req/s, p50 348 / 545 ms at 8 users). Real-model run not done (B-03). Found and fixed: users not taking turns on instant replies; leftover rate-limit keys (now deleted at the end). A wrong request total and an unsupported memory figure in my first draft were corrected. Removed a stray answers-run file in eval/runs written by a 14.04 mutation (fake provider, no key, no cost). 13 new tests; backend 3259 passed, 1 skipped; mutations 14/14.

- TASK-14.05 CI on main: run 49741715063 SUCCESS (backend, frontend and image).

- **TASK-14.06 COMPLETED**: database query analysis (`uv run python -m scripts.db_analysis`, docs/testing/database-analysis.md). The API in process on a throwaway database with 40 organizations of history; every statement explained with its real parameters, every read re-planned with sequential scans off. One missing index added (processing jobs by organization and finish time: 0.55 → 0.14 ms); nothing else flagged. Keyword statistics grow linearly with knowledge-base size (213 ms at 30× the corpus): open decision P-7, not changed. Four errors in my first report draft caught against the JSON and corrected. 12 new tests; backend 3271 passed, 1 skipped; mutations 14/14.

- TASK-14.06 CI on main: run 49750893726 SUCCESS (backend, frontend and image).

- P-7 answered: leave the keyword-statistics query as it is for now; revisit when a knowledge base passes ~10,000 chunks.

- Dropped two leftover scratch databases (`cortex_modeltest_*`, from interrupted test runs) on your go-ahead.
- **TASK-14.07 COMPLETED** (2026-12-18): backend coverage gate in CI (`scripts/coverage_gate.py`; coverage 7.18.0 added as a dev dependency after your approval). Measured: app 98.6 %, services 97.6 %, rag 99.2 % against minimums 80 / 85 / 85. The first measurement said services 82.4 %: coverage was not following SQLAlchemy's greenlets and missed every line after a database call; fixed with `concurrency = ["thread", "greenlet"]`. 9 new tests; mutations 10/10. That the gate fails CI is shown by its exit code locally, not by a failing CI run.

- TASK-14.07 CI on main: run 50252096433 SUCCESS; the gate step printed the same figures as locally (98.6 / 97.6 / 99.2 %). The backend job now takes 5 min 21 s (about 3 min before coverage), within its 15-minute limit.

- **TASK-15.01 COMPLETED** (2026-12-23): OWASP API Top 10 review (docs/architecture/security-review.md). No cross-tenant access found. Six weaknesses reproduced, then fixed: no limit on password-change attempts, reprocessing, new organizations and adding members (which let any user look up accounts and names by email), NUL characters answering 500, and API keys accepted over http. 3293 passed, 1 skipped; mutations 12/12. P-8 (absolute session lifetime) waits for your decision.

- **TASK-15.02 COMPLETED** (2026-12-23): CI job Security with `uv audit` (built into uv, instead of pip-audit), `npm audit` and gitleaks (approved download). No secrets in the history, npm clean, one moderate pillow advisory in code nothing uses, ignored until a fix exists. Each scanner was shown to fail on a planted problem.

- TASK-15.01 and 15.02 CI on main (pushed together): run 51271709144 SUCCESS, all four jobs. Security took 13 s: 139 Python packages, npm 0 findings, 141 commits without secrets. Coverage 98.6 / 97.6 / 99.2 %.

- P-8 answered (2026-12-23): sessions keep having no absolute end for now; ask again before the public deployment.

- **TASK-15.03 COMPLETED** (2026-12-24): security headers for the API and the web app, CORS for listed origins only, trusted hosts, a 256 KiB body limit, no API docs in production (ADR-062). Two weaknesses reproduced first: request bodies of any size were read into memory before the login check, and a forged Host was used for redirects. 3336 passed, 1 skipped; mutations 20/20; the built web app works under the policy without a violation.

- TASK-15.03 CI on main: run 51578797839 SUCCESS, all four jobs, including the header checks on both images. Coverage 98.6 / 97.6 / 99.2 %.

**Exact next task:** **TASK-15.04** (file-processing and prompt-injection risk review).

**How to resume:** say "Resume Cortex development". The assistant reads PROJECT_PLAN, TASK_TRACKER, this log and DECISIONS, checks the repo state, then continues from the next task.
