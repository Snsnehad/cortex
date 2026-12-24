# Cortex — Architecture Decision Records

Format: short ADRs (context → decision → consequences). All ADRs below were accepted with the plan on 2026-11-26; open questions still apply their recommended default until you answer. Superseded decisions stay in the file with a pointer to the replacement. Longer write-ups, when needed, go in `docs/decisions/ADR-NNN-*.md`.

## Pending your input (before/at plan approval)

| # | Question | My recommendation |
|---|---|---|
| P-1 | Which LLM endpoint will you use for development? | Any OpenAI-compatible API you already have a key for, with a cheap/fast model as default. Local Ollama is fine if you'd rather spend nothing (slower, lower quality). |
| P-2 | Default embedding model: local FastEmbed or a paid API? | **Local `BAAI/bge-small-en-v1.5`** (free, offline, CI-friendly). Paid embeddings stay a config option. |
| P-3 | May MEMBERs upload documents, or ADMIN+ only? | MEMBERs may upload; only uploader or ADMIN may delete (ADR-010). |
| P-4 | Will this live on GitHub? | **Answered 2026-11-26: yes, on your personal GitHub account** (not the work account). Commits use a repo-local personal identity. |
| P-5 | Can you raise Docker Desktop memory to 6–8 GB? | Yes, before Phase 5. |
| P-7 | Keyword statistics are counted at every search over all chunks of the searched knowledge bases: 7 ms for the evaluation corpus, 73 ms at 10×, 213 ms at 30× (TASK-14.06, docs/testing/database-analysis.md). Store per-knowledge-base term counts, kept by ingestion and deletion? | **Answered 2026-12-16: leave it for now.** Keep the query; revisit when a knowledge base passes ~10,000 chunks (the stored counts need a table, a migration and changes to ingestion and deletion). |
| P-8 | A session never ends while it is used: each refresh gives a new 14-day token (TASK-15.01, G-2). Give sessions an absolute end? | **Answered 2026-12-23: leave it for now.** Ask again before the public deployment (Phase 16). My recommendation stays 90 days after login: everyone signs in again about four times a year; no new column is needed. |
| P-6 | BM25 keyword weights use Qdrant's collection-wide IDF, so organizations influence each other's keyword ranking and scores (ADR-028 known flaw). How to fix? | **Answered 2026-11-29: compute IDF per organization (option A)** → ADR-033, TASK-08.06. |

---

### ADR-001 — Modular monolith + separate worker processes
* **Status**: Accepted (2026-11-26)
* **Context**: One developer, one data model, strong consistency needs between documents/chunks/jobs.
* **Decision**: Single backend codebase deployed as `api`, `worker`, `beat` processes. Module boundaries enforced by package layout and layering rules, not network boundaries.
* **Consequences**: Simple deploys, shared models, easy refactoring. Worker can scale independently. A module could be extracted later if a real need appears.

### ADR-002 — PostgreSQL is the source of truth; Qdrant is a derived index
* **Status**: Accepted (2026-11-26)
* **Context**: There are no distributed transactions across PG and Qdrant.
* **Decision**: All chunk text and metadata live in PG. Qdrant holds vectors + minimal filter payload (ids, org, kb, document, chunk_index, page). Writes go PG first; Qdrant is rebuilt/repaired from PG by idempotent tasks and a reconciler.
* **Consequences**: Retrieval needs a PG hydration step (one PK lookup query, cheap). Qdrant can be fully rebuilt from PG at any time.

### ADR-003 — `uv` for Python environment and dependency management
* **Status**: Accepted (2026-11-26)
* **Context**: No system Python on PATH; uv 0.13 with CPython 3.12.16 already installed. Need reproducible installs locally, in Docker and CI.
* **Decision**: `uv` + `pyproject.toml` + committed `uv.lock`; Python pinned to 3.12.
* **Consequences**: Fast, reproducible installs; one tool for venvs and Python versions. Contributors need uv (single binary).

### ADR-004 — Async SQLAlchemy with psycopg 3; workers reuse async services via `asyncio.run`
* **Status**: Accepted (2026-11-26)
* **Context**: FastAPI benefits from async I/O (LLM calls, DB). Celery tasks are synchronous. Maintaining sync + async repositories would duplicate code.
* **Decision**: Async repositories/services only. Celery tasks are thin sync wrappers calling `asyncio.run(...)`. Each worker process creates its own engine after fork.
* **Consequences**: One code path. Small per-task event loop overhead (negligible versus parsing/embedding). Must never share engines across forked processes.
* **Amendment (2026-11-27, TASK-05.01)**: not `asyncio.run()` per task. It creates a new event loop each time, and an async pool's connections belong to the loop that opened them, so from the second task on pooled connections are unusable (proven: with `asyncio.run` the second task fails). Instead each worker process keeps one `asyncio.Runner` for its lifetime, and the engine lives on that loop (`app/workers/runtime.py`). The context is created lazily in the process that uses it and rebuilt when the pid changes, so a forked child never reuses its parent's pool; it is disposed on `worker_process_shutdown`.

* **Amendment 2 (2026-11-28, TASK-06.07)**: Celery's soft time limit raises `SoftTimeLimitExceeded` from a signal handler. While the loop *waits* (I/O, a worker thread) that exception surfaces in the loop's own code and escapes `runner.run`, leaving the coroutine pending: it would resume inside the next task. `run_async` now cancels the stranded coroutine with `SOFT_TIME_LIMIT_CANCEL` and runs it to its end; `run_job` records that as `TIME_LIMIT_EXCEEDED` (retried). A signal landing inside a loop callback is only logged by asyncio; the hard limit then ends the process and the lease runs out (reconciler). Tested with a selector that raises from `select()`.
### ADR-005 — Org scope in the URL path, verified server-side on every request
* **Status**: Accepted (2026-11-26)
* **Context**: Requirement: never trust org ids from the frontend, but users can belong to several orgs.
* **Decision**: Org-scoped routes are `/orgs/{org_id}/…`. The path id is a claim; the `OrgContext` dependency verifies membership and role. Non-members get 404. All repositories require `organization_id`.
* **Alternatives**: org id in JWT (forces re-login on org switch, stale roles); `X-Org-Id` header (equivalent, less visible/RESTful).
* **Consequences**: Explicit, cache-friendly, easy to test with an isolation route registry.

### ADR-006 — Short JWT access tokens + rotating opaque refresh tokens in HttpOnly cookie
* **Status**: Accepted (2026-11-26)
* **Context**: SPA must stay logged in without storing long-lived secrets in JS-readable storage.
* **Decision**: 15-min HS256 access JWT kept in memory; 14-day opaque refresh token, SHA-256 hashed in DB, rotated on use, reuse ⇒ family revoked; cookie `HttpOnly; Secure; SameSite=Strict; Path=/api/v1/auth`, plus custom header requirement on `/auth/refresh` against CSRF.
* **Consequences**: XSS cannot steal the refresh token; logout is real (server-side revoke). Access tokens remain valid until expiry (≤15 min) after logout — accepted and documented. Swagger UI testing uses the login response's access token.

### ADR-007 — One Qdrant collection per embedding profile, tenant via indexed payload
* **Status**: Accepted (2026-11-26)
* **Context**: Collection-per-tenant scales poorly in Qdrant; mixing embedding models in one vector space is invalid.
* **Decision**: Collection per *embedding profile*, shared by all orgs; `organization_id` payload index with `is_tenant=true`; `knowledge_base_id`, `document_id` keyword indexes; named vectors `dense` and `sparse` (IDF modifier).
* **Consequences**: Efficient multi-tenant storage; tenant filter is mandatory and enforced in the wrapper (searches without it raise).

### ADR-008 — Embedding versioning through "embedding profiles"
* **Status**: Accepted (2026-11-26)
* **Decision**: Profile = provider + model + dimensions + version → collection name. KB is pinned to a profile; chunks/documents record the profile they were built with. Model change = reindex into a new collection, flip KB when complete.
* **Consequences**: No mixed vectors; controlled reindexing; temporary double storage during migration.

* **Implementation (2026-11-28, TASK-07.02)**: `app/rag/embeddings/profiles.py`. The profile name stays `<model>__<dimensions>__v<version>` (already stored on knowledge bases; the provider is recorded on `EmbeddingProfile` but not in the name, so switching between equivalent providers of the same model does not orphan data; bump `profile_version` whenever vectors would differ). Collection name: `<collection_prefix><slug>_<8 hex of sha256(name)>`. A deployment serves one active profile; ingest refuses a knowledge base pinned to another (`EMBEDDING_PROFILE_MISMATCH`, permanent) until it is reindexed (TASK-07.08). The worker refuses to start (`worker_init` → exit 1) when the configured dimensions differ from the fastembed model's (read from fastembed's model list, no download) or the remote provider has no URL; an existing collection of another vector size is refused (`check_collection`, used by TASK-07.03). Profile names are validated to fit their varchar(120) columns.
### ADR-009 — pypdf for PDF extraction (not PyMuPDF)
* **Status**: Accepted (2026-11-26)
* **Context**: PyMuPDF is faster/better on layout but AGPL-licensed; pypdf is BSD and pure Python.
* **Decision**: pypdf for MVP behind the parser protocol; PyMuPDF/pdfplumber can be swapped in later if quality measurements justify it and licensing is acceptable.
* **Consequences**: Somewhat weaker multi-column/table handling; mitigated by cleaner and measured via eval set.
* **Note (2026-11-28, TASK-06.01)**: installed as `pypdf[crypto]`. Many PDFs are AES-encrypted with an *empty* user password (restrictions only); decrypting them needs `cryptography`, which was otherwise only a dev dependency. Text uses pypdf's default ("plain") mode, which keeps multi-column text column by column; "layout" mode interleaves columns line by line.
* **Note (2026-11-28, TASK-06.02)**: DOCX is parsed with the standard library (`zipfile` + `XMLPullParser`), not python-docx. python-docx loads the whole package, images included, into memory; streaming reads only `word/document.xml` and `word/styles.xml` through a byte-counting reader and discards each finished element (measured: 5.8 MiB peak for 50,000 paragraphs, 22.6 MiB without discarding), refuses any XML `DOCTYPE`, and needs no extra dependency.

### ADR-010 — Upload and delete permissions
* **Status**: Accepted (2026-11-26) (see P-3)
* **Decision**: MEMBER+ can upload and reprocess; delete allowed to the uploader or ADMIN+; KB management ADMIN+.

### ADR-011 — Redis sliding-window rate limiting implemented in-house
* **Status**: Accepted (2026-11-26)
* **Context**: Popular libraries add little over ~40 lines of Redis logic and some are poorly maintained.
* **Decision**: Small limiter (sorted-set or fixed-window-with-weight) used as a FastAPI dependency with per-route policies. Fail-closed on auth routes, fail-open elsewhere when Redis is down.
* **Consequences**: Fully understood and tested code; one less dependency.
* **Implementation (TASK-03.07, 2026-11-27)**: sliding-window *log* (one sorted set per key) in a single Lua script, so check-and-record is atomic (30 concurrent requests against a limit of 5 → exactly 5 pass; a non-atomic variant fails the test). Clock = Redis `TIME` (shared across API processes). Rejections are not recorded. Keys hold `sha256(identity)`, never a raw IP or email. Auth policies fail closed; the upload quota (TASK-04.05) fails open, because it limits cost rather than protecting credentials.

### ADR-012 — Local ONNX models (FastEmbed) for dense, sparse and reranking by default
* **Status**: Accepted (2026-11-26)
* **Context**: PyTorch-based sentence-transformers add multi-GB images; tests must run offline and free.
* **Decision**: FastEmbed (ONNX Runtime) for `bge-small-en-v1.5` dense, `Qdrant/bm25` sparse, `ms-marco-MiniLM-L-6-v2` cross-encoder. Model files cached in a volume, downloaded at image build or first start.
* **Consequences**: Small images, CPU-only, deterministic tests. Quality ceiling lower than large API models — measured by the eval harness, swappable via config.

### ADR-013 — Hybrid fusion in application code (weighted RRF)
* **Status**: Accepted (2026-11-26)
* **Decision**: Run dense and sparse queries (Qdrant prefetch or two calls) and fuse in Python with weighted RRF so weights are configurable and the algorithm is visible and unit-tested. Qdrant's built-in fusion is benchmarked as a comparison.
* **Consequences**: Slightly more data transferred; full control and explainability.
* **Implementation (2026-11-29, TASK-09.01)**: `reciprocal_rank_fusion` (`app/rag/retrieval/fusion.py`): `score = Σ wᵢ / (k + rankᵢ)` over named lists, ranks 1-based among each list's distinct chunks (a duplicate inside a list is dropped and the rest moves up), a list with weight 0 ignored entirely, ties broken by best rank, then number of lists, then chunk id (fully deterministic). Each fused hit keeps its per-list ranks and original scores (explainability). Qdrant's built-in fusion is not used: it would apply the same per-scope keyword weights only if the query carried them, and the comparison benchmark is left for the retrieval evaluation (TASK-14.03).

### ADR-014 — Keyset pagination
* **Status**: Accepted (2026-11-26)
* **Decision**: Opaque cursor over `(sort_key, id)`; no total counts on large lists.
* **Consequences**: Stable under concurrent inserts and O(log n) per page; UI shows "Load more" rather than numbered pages.

### ADR-015 — Celery workers run only in Linux containers
* **Status**: Accepted (2026-11-26)
* **Context**: Celery does not officially support Windows.
* **Decision**: API may run on the host for fast iteration, but worker and beat always run in Docker.

### ADR-016 — Configuration: nested `CORTEX_*` variables, fail-fast validation
* **Status**: Accepted (2026-11-26, TASK-01.03)
* **Context**: Misconfiguration is a top cause of production incidents and secret leaks; typos in env var names are silently ignored by most settings libraries.
* **Decision**: One `Settings` (pydantic-settings) with nested groups addressed as `CORTEX_<GROUP>__<FIELD>`. Secrets are `SecretStr`. Unknown `CORTEX_*` variables (env or `.env`) are rejected. In `staging`/`production` startup fails unless: non-default JWT secret ≥ 32 chars, non-default DB password, `debug=false`, explicit `https://` CORS origins, S3 storage, secure refresh cookie. `.env.example` is kept in sync by a test.
* **Consequences**: A bad deployment fails at boot with a list of every problem instead of running insecurely. Adding a setting requires documenting it in `.env.example` (CI enforces).

### ADR-017 — Dedicated local host-port block for Cortex
* **Status**: Accepted (2026-11-26, TASK-01.04)
* **Context**: The development machine runs other projects whose containers bind the default ports (a work Redis on 6379, Qdrant on 6333, several Postgres instances). Stopping them is not acceptable.
* **Decision**: Cortex binds host ports 15432 (Postgres), 16379 (Redis), 16333/16334 (Qdrant), all on 127.0.0.1 only. Inside Docker the standard ports are unchanged. Backend defaults and `.env.example` use these ports. The Postgres host port follows `CORTEX_DATABASE__PORT`.
* **Consequences**: Cortex runs side by side with other projects. Deployed environments are unaffected (they set URLs explicitly).

### ADR-018 — Windows host development: 127.0.0.1 and the selector event loop
* **Status**: Accepted (2026-11-26, TASK-01.06)
* **Context**: Two Windows-only problems surfaced while testing readiness against the live stack. (1) `localhost` resolves to `::1` first. Async clients then spend ~2 s per connection before falling back to IPv4, because compose binds IPv4 only. Measured: Postgres 10 s, Redis 2 s, versus 24 ms / 11 ms on `127.0.0.1`. (2) psycopg 3's async mode does not support the Proactor event loop that Windows and uvicorn use by default (`InterfaceError`).
* **Decision**: Local defaults and `.env.example` use `127.0.0.1`. Tests run AnyIO on `asyncio.SelectorEventLoop` on Windows (`tests/conftest.py`). Running uvicorn on Windows without `--reload` requires `--loop asyncio:SelectorEventLoop` (documented). Containers and CI (Linux) need neither.
* **Alternatives**: binding compose ports on `::1` as well (Docker Desktop IPv6 support varies); asyncpg instead of psycopg (works with Proactor, but loses the single sync+async driver from ADR-004).
* **Consequences**: Fast, reliable local runs on Windows. One extra flag in one documented situation.

### ADR-019 — Standard asyncio event loop in containers (not uvloop)
* **Status**: Accepted (2026-11-26, TASK-01.05)
* **Context**: In a dependency outage (Redis stopped, so Docker DNS cannot resolve `redis`), readiness checks time out and their DNS lookups are cancelled. Under uvloop each cancelled lookup was logged as "Future exception was never retrieved … gaierror". Measured in the same outage: uvloop 4 spurious lines, asyncio 0, with identical health results.
* **Decision**: The image runs `uvicorn … --loop asyncio`. Tests, Windows development and containers all use the standard loop.
* **Consequences**: Clean logs during incidents and one event-loop implementation everywhere. We give up uvloop's raw loop throughput, which matters little because latency is dominated by PostgreSQL, embedding and LLM calls. Revisit with Phase 14 load-test numbers (`uvicorn[standard]` still installs uvloop, so switching back is a one-flag change).

### ADR-020 — Conversation ownership is tied to organization membership
* **Status**: Accepted (2026-11-26, TASK-02.05); **confirmed final by the project owner on 2026-11-27** (keep deleting a removed member's conversations)
* **Context**: The design referenced `users` from `conversations.user_id`. That allows a conversation in an organization whose owner is not (or no longer) a member, so tenant access would rely only on application checks. Conversations are private to their creator.
* **Decision**: Composite FK `conversations (organization_id, user_id)` → `organization_memberships (organization_id, user_id)` ON DELETE CASCADE.
* **Consequences**: The database refuses non-member ownership. **Removing a member deletes their conversations in that organization.** Nobody else could read them, so this is data minimisation rather than loss of shared data. Alternatives considered and rejected: `ON DELETE RESTRICT` (removal blocked until the conversations are handled) and a soft "archived" state. Covered by `test_removing_a_member_deletes_their_conversations_adr_020`.

### ADR-021 — Argon2id parameters and password policy
* **Status**: Accepted (2026-11-26, TASK-03.01)
* **Context**: Password hashes must make offline guessing expensive without making logins slow or memory-hungry. pwdlib's default is Argon2id m=64 MiB, t=3, p=4. The policy must follow current guidance rather than habit.
* **Decision**: Argon2id with **m=19 MiB, t=2, p=1** (OWASP Password Storage Cheat Sheet minimum recommendation). Hashes are rehashed transparently on successful login when parameters change. Passwords are NFKC-normalised. Policy per NIST SP 800-63B: 12 to 128 characters, not only whitespace, not the email or its local part, and **no composition rules**. Hashing runs in a worker thread from async code. Unknown-email logins call `dummy_verify` so timing does not reveal which emails exist.
* **Measured** (dev machine): hash/verify ≈ 53 ms (library default ≈ 116 ms). Memory per concurrent hash: 19 MiB (20 parallel logins ≈ 380 MB, versus ≈ 1.3 GB at the default).
* **Consequences**: Strong against GPU cracking (memory-hard), affordable for the API. Raising the parameters later needs no migration: users upgrade on their next login. Not done (possible enhancement): checking new passwords against breached-password lists (e.g. the HIBP k-anonymity API).

### ADR-022 — Strict refresh-token reuse detection (no grace period)
* **Status**: Accepted (2026-11-27, TASK-03.03)
* **Context**: Refresh tokens rotate on every use. If an old (already replaced or revoked) token is presented, either it was stolen or the legitimate client sent the same token twice (two tabs refreshing at once). Some providers allow a short "reuse interval" to tolerate the second case.
* **Decision**: No grace period. Any reuse revokes the whole family (committed before the 401) and logs `auth.refresh_token_reuse_detected` (ids only). Unknown and reused tokens get the same response (`INVALID_REFRESH_TOKEN`), so an attacker learns nothing. Expired tokens return `REFRESH_TOKEN_EXPIRED`. Rows are locked with `SELECT … FOR UPDATE`, so concurrent use of one token is serialised: exactly one rotation succeeds, then the family is revoked (tested).
* **Consequences**: A stolen refresh token is useful only until the legitimate client next refreshes. The cost is that a client sending two concurrent refreshes logs itself out, so the SPA must run at most one refresh at a time (single-flight, TASK-12.02). Tokens are stored as SHA-256 digests (256-bit random values need no slow hash). Sessions slide: each rotation grants a fresh `refresh_token_ttl_days`. An absolute maximum session age is a possible later addition.

### ADR-023 — Stream uploads through python-multipart; detect type from bytes
* **Status**: Accepted (2026-11-27, TASK-04.03)
* **Context**: FastAPI's `UploadFile` parses the whole request body into a temporary file before the route runs, so a size limit can only be checked after the server has received everything. The client's `Content-Type` and file extension say nothing reliable about the content.
* **Decision**: The upload route reads `request.stream()` and feeds python-multipart's push parser (`app/uploads/receive.py`). A declared `Content-Length` over the limit is refused before reading; the file part is counted and hashed as it arrives (413 one byte over); the whole body is capped at limit + 64 KiB (multipart epilogues are otherwise unbounded). Exactly one part, named `file`, with a filename. The type is decided from content only (`app/uploads/detect.py`, standard library): `%PDF-1.x/2.x` header; DOCX = ZIP with the WordprocessingML main content type and `word/document.xml`, refusing macro-enabled files, templates, other Office formats, encrypted entries and declared zip bombs; text = strict UTF-8 without NUL/control characters (`.md` selects `text/markdown`). No libmagic.
* **Consequences**: Oversized uploads cost the server at most ~1 MiB of reading. Detection is predictable and dependency-free, but narrow: non-UTF-8 text (e.g. Latin-1) is refused with a clear reason. ZIP limits rely on declared sizes, so the DOCX parser (Phase 6) must also cap actual decompressed bytes. A PDF-header polyglot is stored as a PDF and always downloaded as an attachment.
* **Follow-up done (2026-11-28, TASK-06.02)**: the DOCX parser now caps the bytes *actually* decompressed (`app/rag/ingestion/archive.py`, 64 MiB for `document.xml`), so a lying ZIP directory no longer matters.
* **Amendment (2026-11-28, project owner's decision, TASK-06.03)**: text may also be **UTF-16 when it starts with its byte-order mark** (what Windows Notepad saves as "Unicode"): unambiguous, so it is decoded strictly with the same control-character checks. UTF-16 without a BOM and legacy 8-bit encodings (Windows-1252, Latin-1 …) stay refused: they can only be guessed, and an 8-bit code page gives every byte a meaning, so a guess would let binary files through as text. One rule shared by intake and the parser: `app.uploads.detect.text_encoding`.

### ADR-024 — Approximate token counting until the embedding tokenizer arrives
* **Status**: Accepted (2026-11-28, project owner's decision, TASK-06.05)
* **Context**: Chunk sizes must be measured in the embedding model's tokens (bge-small reads at most 512 and silently drops the rest), but the model and its tokenizer arrive only in Phase 7. Loading a tokenizer now would add a dependency and memory to the worker before anything embeds.
* **Decision**: Chunking counts tokens through a `TokenCounter` protocol. For now `ApproximateTokenCounter` (`app/rag/chunking/tokens.py`) estimates with fixed rules that **deliberately overestimate** (a word is at least 1 token plus 1 per 4 letters beyond 4; 1 per 3 digits; 1 per punctuation or CJK character). Chunks are capped at `min(chunk_size_tokens, embeddings.max_input_tokens - 2)`, leaving room for the model's two special tokens.
* **Consequences**: Chunks come out somewhat smaller than they could be, never longer than the model reads. Phase 7 must swap in the exact tokenizer behind the same protocol, measure how far the estimate was off, and re-chunk existing documents if sizes change materially (chunk ids are deterministic, so re-processing overwrites).

* **Amendment (2026-11-28, TASK-07.01) — measured, and the premise was wrong**: against bge-small's real tokenizer the estimate is 1.2-1.9x for English text (chunks up to half the intended size) but 0.70x for a German compound-word sentence: it **can undercount**, so "never longer than the model reads" does not hold for every language. `TokenizerCounter` (exact, from the model's own tokenizer, special tokens excluded, truncation off on a private copy) now exists; the ingest worker switches to it when it loads the model (TASK-07.05), and documents chunked before that should be reprocessed.
### ADR-025 — Cooperative extraction limits (pages, characters, time)
* **Status**: Accepted (2026-11-28, TASK-06.07)
* **Context**: One oversized or pathological document must not exhaust a worker's memory or hold it for the whole Celery time limit. Threads cannot be killed, and the job lease is renewed only between stages, so a stage running longer than the lease would lose the job.
* **Decision**: Parsers receive an `ExtractionBudget` (`app/rag/ingestion/parsed.py`) built from `ingestion.max_pages`, `ingestion.max_characters` and `ingestion.max_extraction_seconds`. The page count is checked before any page is extracted, characters are counted as text is produced, and the deadline is checked between pages, paragraphs and lines and after cleaning. A document over a limit fails at once and permanently (`TOO_MANY_PAGES`, `TEXT_TOO_LONG`, `EXTRACTION_TIMEOUT`) with a message asking to split it. Settings validation requires the extraction deadline to be below the job lease and the Celery soft limit.
* **Consequences**: Memory and time per document are bounded without killing threads; Celery's soft/hard limits stay as backstops for everything else. Retrying cannot help a document over a limit, so these failures are permanent. Character counts include line breaks, so the limit is approximate by a few percent.

### ADR-026 — Embedding providers; local model with the ONNX memory arena off
* **Status**: Accepted (2026-11-28, TASK-07.01; project owner approved installing fastembed after seeing its size)
* **Context**: Ingestion and search need dense vectors. The owner asked to keep storage and RAM low; Docker Desktop has ~2.8 GB.
* **Decision**: One `EmbeddingProvider` protocol (`model`, `dimensions`, `embed_documents`, `embed_query`, `aclose`) with three implementations: `FastEmbedProvider` (local ONNX, default; model loaded on first use into `embeddings.cache_dir`), `OpenAICompatibleProvider` (batches, timeouts, retries of 429/5xx/timeouts/connection errors with full-jitter backoff honouring `Retry-After` up to a cap) and `FakeEmbedder` (deterministic feature hashing, for tests). Errors are split into `EmbeddingUnavailableError` (retry later) and `EmbeddingRequestError` (permanent); neither carries texts or keys. The ONNX memory arena is **off** by default: measured 2026-11-28 on the dev machine (Windows, 1 ONNX thread, ~440-token chunks): import 63 MiB, model loaded ~200 MiB RSS; peak with the ONNX memory arena 309/428/648/760 MiB at batch 4/8/16/32, without it 203-208 MiB at every batch size; 1.7-2.3 chunks/s.
* **Consequences**: fastembed adds ~60 MB of wheels (onnxruntime 28 MB, numpy 16 MB; the dev venv grew 132 MB) and the image grows similarly; the model is 67 MB, cached in CI. A worker process holding the model needs ~185 MiB more; with two worker processes that is close to the current 512 MiB worker limit, to be measured in the container and decided in TASK-07.05. The API will need the model for query embedding (Phase 8). HTTP tests use httpx's MockTransport instead of respx (one dependency fewer).

* **Correction (2026-11-29, TASK-07.05) — the RAM figures above understated the peak**: they were sampled *after* each embedding call returned, not during it. Measured properly inside the worker image (Linux, `VmHWM` / cgroup `memory.peak`): the model alone is ~340 MB once loaded; the process peaks at 432 MB with batches of 4, 542 MB with 8, ~570 MB with 32 (attention scales with batch × sequence²: 32 × 12 heads × 512² floats ≈ 384 MiB). `MALLOC_ARENA_MAX=2` made no difference. At 512 MiB the worker's task process was killed (signal 9) while embedding. Hence `embeddings.local_batch_size` (default 4; speed barely changes) and ADR-029.
### ADR-027 — Qdrant through its REST API with httpx, not qdrant-client
* **Status**: Accepted (2026-11-28, TASK-07.03; project owner's decision after seeing the measurements)
* **Context**: TECH_STACK named the official `qdrant-client`. Measured: ~8 MB of wheels (grpcio 7.4 MB; the venv grew 17 MB), but importing it adds **~79 MiB RSS** to a process that already runs the API (numpy +12 MiB and grpc +4 MiB are a small part; the rest is its generated request/response models). Every process that touches the index (the API and each worker process) would pay that: ~240 MiB with two workers. The owner asked to keep RAM low.
* **Decision**: `app/rag/index/vector_index.py` calls the few REST endpoints needed (collections, payload indexes, upsert, delete and count by filter, query) with httpx, already a dependency. Request shapes are kept honest by integration tests against the same Qdrant version as compose and CI (1.20.2).
* **Consequences**: Near-zero extra memory, one dependency fewer. We maintain ~150 lines of request code and must re-run the integration tests when upgrading Qdrant. Tenant safety is built into the wrapper: every read and delete needs a `TenantScope` (organization required, refused before any request otherwise), the organization is always a `must` filter, and results are re-checked for the tenant. Collections use per-tenant HNSW graphs (`payload_m: 16`, `m: 0`) with `organization_id` as the tenant index.

### ADR-028 — BM25 sparse vectors from fastembed, IDF computed by Qdrant
* **Status**: Accepted (2026-11-28, TASK-07.04)
* **Context**: Hybrid search needs keyword matching for names, codes and rare terms that dense vectors blur. The owner asked to keep storage and RAM low.
* **Decision**: `Bm25Encoder` (`app/rag/embeddings/sparse.py`) uses fastembed's `Qdrant/bm25`: a stopword list and a stemmer, no neural model. Documents get BM25 term-frequency weights (k 1.2, b 0.75, average length 256); queries weight each distinct term 1; the inverse document frequency is left to the collection's `idf` modifier, so it always reflects the live index without re-encoding. Measured: files < 1 MB, +5 MiB loaded on top of fastembed's import (shared with the dense model), 500 long texts in 0.6 s. Language (stopwords and stemmer) is `embeddings.sparse_language` (default English).
* **Consequences**: Stopword-only text has no sparse vector (stored without one; found by dense search only). Changing the sparse model or language changes stored vectors: bump `embeddings.profile_version` (a new collection), as for the dense model. Non-English documents get English stemming unless the language is changed.

* **Known flaw (found 2026-11-29, TASK-08.05) — IDF is computed across all organizations**: Qdrant's `idf` modifier uses the statistics of the whole collection, and one collection holds every organization's chunks. Demonstrated in a scratch collection: organization A's scores for "vacation days" moved from Vacation 3.392 / Payroll 1.148 to 5.177 / 5.120 after organization B added 50 vacation notes; in the dev collection the order flipped. Consequences: another organization's documents change your keyword ranking, and score changes over time reveal which words occur in other organizations' documents (a low-bandwidth side channel). Dense search and all filtering are unaffected (no foreign chunk is ever returned). **Fixed in TASK-08.06 (ADR-033)**, the owner's choice of P-6: IDF per search scope from PostgreSQL; the collection no longer uses Qdrant's modifier (profile v2).
### ADR-029 — Worker memory: 768 MiB with local embedding batches of 4
* **Status**: Accepted (2026-11-29, TASK-07.05; project owner's decision after the measurements)
* **Context**: With the embedding model in the worker, the 512 MiB container limit was exceeded: the task process was killed (signal 9) while embedding a 30-page PDF; the message was redelivered and the job recovered by the reconciler, but would have failed the same way every attempt. Docker Desktop has ~2.8 GB in total.
* **Decision**: Worker `mem_limit` 768m (opt-in container); `embeddings.local_batch_size` 4 (the remote API keeps `batch_size` 32). The models live in their own volume (`model_cache:/data/models`, `HF_HOME` inside it): the root filesystem is read-only and /tmp is memory.
* **Consequences**: Verified end to end in the container: a 30-page PDF (68 chunks) READY 116 s after upload; container peak 482 MiB of 768, ~390 MiB at rest with the model loaded; the previously killed document then succeeded on its third attempt. ~1 chunk/s with one ONNX thread (benchmarked in TASK-07.07). A process holding the model should be measured again when the API starts embedding queries (Phase 8).

### ADR-030 — Index consistency check: Qdrant read before PostgreSQL, repair by re-processing
* **Status**: Accepted (2026-11-29, TASK-07.06)
* **Context**: PostgreSQL is the source of truth and Qdrant a derived index (ADR-002). Crashes between steps, removed organizations or manual changes can leave points without a document, points of failed documents, or READY documents whose points are missing or extra.
* **Decision**: A beat task (`cortex.reconcile_index`, hourly by default) checks a random selection of organizations per run (`worker.index_reconcile_max_organizations`, default 50). Per organization it reads per-document point counts with one Qdrant facet request (tenant-scoped), **then** the documents from PostgreSQL. Orphans (no PG row) and points of FAILED documents are purged; READY documents of the active profile whose count differs from `chunk_count` are counted again and, if still wrong, re-processed (new INGEST job under the row lock, only if still READY; the one-active-job index refuses duplicates). Documents in flux are left to their job. Finding organizations that have points but no documents needs one facet without a tenant filter (`organizations_with_points`, ids only, maintenance only).
* **Consequences**: Reading Qdrant first means a document indexed during the check is already in PostgreSQL when PostgreSQL is read, so it cannot be taken for an orphan (rows are written before points and removed after them). Qdrant keeps listing a facet value with count 0 after its points are deleted; such values are ignored (found by a test). Only the active profile's collection is checked. Re-processing is heavier than re-upserting the missing points, but it rewrites the document's points exactly from its source of truth.

### ADR-031 — Retrieval scope: resolved from PostgreSQL, all or nothing, never empty-as-everything
* **Status**: Accepted (2026-11-29, TASK-08.01)
* **Context**: Every search must stay inside the caller's organization and its live knowledge bases. The vector index already refuses unscoped reads (ADR-027), but a scope built carelessly could still widen a search: a `TenantScope` with no knowledge base ids covers the whole organization, deleted knowledge bases included.
* **Decision**: `resolve_search_scope` (`app/rag/retrieval/scope.py`) builds a `SearchScope` from the request's `OrgContext` (the organization is never taken from the request body) and PostgreSQL: all live knowledge bases of the organization on the active embedding profile, or exactly the ones asked for (up to 50). A list with any unknown, deleted or foreign id is refused as a whole with 404 `KNOWLEDGE_BASE_NOT_FOUND` (no partial answers that would reveal which ids exist); a listed knowledge base of another profile is refused with 409 `EMBEDDING_PROFILE_MISMATCH`; unlisted ones of another profile are reported as `needs_reindex`. An empty scope has no filter (`SearchScope.tenant` raises): the caller returns no hits.
* **Consequences**: Every member may search every live knowledge base of the organization (no per-knowledge-base permissions, ADR-010); adding such permissions later changes only this function. The filter always carries both the organization and the knowledge base ids.

### ADR-032 — Query embedding in the API: loaded on the first search, 512 MiB container
* **Status**: Accepted (2026-11-29, TASK-08.02; project owner's decision after the measurements)
* **Context**: A search embeds the question with the documents' model. Measured in the backend image: the API process holds ~110 MiB; with the model loaded ~347 MiB (loading takes 5.7 s); a question takes 13-29 ms and adds no memory (12 at once: 264 ms, peak 348 MiB).
* **Decision**: The API builds its embedding provider and vector index at startup but loads nothing: the model loads on the first search (that search waits ~6 s). The API container gets `mem_limit: 512m` and the shared `model_cache` volume (read-only root filesystem). A test in a fresh interpreter proves that building the app imports neither fastembed nor onnxruntime.
* **Verified (TASK-08.05)** in the container with a real search through the endpoint: API cgroup 139 MiB before, peak 410 MiB after the first search (of 512 MiB); first search 5.2 s, later searches 15-48 ms on the server.
* **Consequences**: An API nobody searches stays at ~110 MiB; one that has searched holds ~350 MiB. The first search after a restart is slow. Alternatives rejected: loading at startup (always +240 MiB, slower start) and embedding questions in the worker (a broker round trip per search, and search would depend on the worker).

### ADR-033 — Keyword IDF per search scope, computed from PostgreSQL
* **Status**: Accepted (2026-11-29, TASK-08.06; project owner's choice of option A for P-6)
* **Context**: ADR-028 let Qdrant compute BM25's inverse document frequency with the collection's `idf` modifier. A collection holds every organization's chunks, so one organization's documents changed another's keyword ranking and scores (demonstrated in TASK-08.05: 3.392 / 1.148 → 5.177 / 5.120), and score changes leaked which words occur in other organizations' documents. Alternatives considered: one collection per organization (overhead per collection, a different multitenancy model), no IDF at all (weaker ranking), accepting it.
* **Decision**: Every chunk stores its BM25 term ids (`document_chunks.sparse_term_ids`, bigint[], GIN index), written in the indexing transaction. At query time `scope_idf` (`app/rag/retrieval/term_stats.py`) counts, in one PostgreSQL query, the searchable chunks of the scope (organization, the knowledge bases searched, the active profile, READY documents, chunks with term ids) and how many contain each query term, and weights each query term with idf = ln((N − df + 0.5)/(df + 0.5) + 1); words absent from the scope are dropped. The collection's sparse vector has no modifier, so a score is Σ idf × the chunk's BM25 weight. Collections with Qdrant's modifier are refused; the profile version went to 2 (a new collection).
* **Consequences**: Keyword ranking and scores depend only on the knowledge bases searched: proven by a test where another organization adds 50 documents and the results stay identical to the last digit, and by direct tests of what is counted. The statistics are derived, never stored as counters, so they cannot drift. Cost: one extra query per keyword search that scans the scope's chunks (fine at this scale; cache N and df per knowledge base if tenants grow large). Knowledge bases created before (profile v1) need a reindex (TASK-07.08); in development these were only throwaway test accounts.

### ADR-034 — Cross-encoder reranking: built, off by default
* **Status**: Accepted (2026-11-29, TASK-09.02; project owner's decision after the measurements)
* **Context**: A cross-encoder (fastembed `TextCrossEncoder`, ms-marco-MiniLM-L-6-v2, 80 MB) re-scores each (question, passage) pair jointly and orders relevance better than retrieval scores. Measured in the backend image with everything a search needs loaded (API process ~340 MiB): the model adds ~120 MiB; reranking 30 near-full chunks took 9.6-12.7 s with a 597-820 MiB peak (batch 4-30), 10 full chunks 3.2 s / 567 MiB, 10 chunks cut to ~250 tokens 1.7 s (1 thread) or 1.0 s (2 threads) at ~490 MiB. The API's limit is 512 MiB. Whether it improves this project's answers is only measurable in the Phase 14 evaluation.
* **Decision**: Build it and keep it **off by default** (`rag.rerank_enabled=false`). `CrossEncoderReranker` (`app/rag/retrieval/rerank.py`): loaded on first use, in a worker thread, batches of 4, ONNX arena off; each candidate cut to `rag.rerank_max_words` (200) words; `rag.rerank_top_n` 10, `rag.rerank_threads` 2 (the measured workable configuration). `NoOpReranker` keeps the order. Whether a search reranks is the retrieval pipeline's decision (TASK-09.03: the setting, or a per-request override).
* **Consequences**: Search stays fast and the API within 512 MiB by default. Turning it on costs ~1 s per search and needs the API limit raised (~490 MiB process peak, too close to 512). Revisit with the evaluation's numbers (TASK-14.03/14.04).
* **Implementation note (2026-12-01, TASK-09.03)**: a request may switch reranking **off** at any time but **on only where `rag.rerank_enabled` allows it** (else 422 `RERANK_DISABLED`): otherwise any admin's single request could make the API load the model and go past its memory limit. The pipeline reranks the first `rerank_top_n` hydrated candidates only; `final_k` may not exceed `rerank_top_n` while reranking (checked in the settings and per request).

### ADR-035 — Retrieval trace and Prometheus metrics; /metrics needs a token when deployed
* **Status**: Accepted (2026-12-01, TASK-09.04)
* **Context**: Retrieval has up to nine stages whose cost differs by orders of magnitude (fusion ~0.1 ms, a first model load ~5 s, reranking ~1 s). Each search must say where its time went, and the API must expose the same numbers to Prometheus (ARCHITECTURE: `prometheus-client`). `/metrics` was specified as "not routed publicly", which a deployment can get wrong.
* **Decision**:
  * `RetrievalTrace` (`app/rag/retrieval/trace.py`): stage timings in order, counts (hits per retriever, candidates, hydrated, dropped, reranked, below_min_score, returned), total, outcome. The caller starts it (and times scope resolution); the pipeline completes it and records the metrics **once**, failed runs included (outcome `error`, also for a refused scope). It never holds the question or any text, so it is logged (`search.done`) and returned (`trace` in the search response, replacing `timings_ms`, `candidates` and `dropped`).
  * Metrics (`app/core/metrics.py`, default registry, which adds process memory/CPU): `cortex_retrieval_stage_seconds{stage, mode}`, `cortex_retrieval_seconds{mode, rerank}` (histograms, 1 ms to 10 s), `cortex_retrieval_searches_total{mode, outcome}`, `cortex_retrieval_dropped_hits_total` (index/database drift). **Labels never identify a tenant, user or question** (bounded series, nothing private in the exposition). The API is one process, so no multiprocess mode is needed.
  * `GET /metrics` (outside `/api/v1`; in the OpenAPI schema, since no route may hide from the tenant-isolation registry; classified as not tenant-scoped; logged at debug like health probes). `metrics.token` set → `Authorization: Bearer <token>` required (constant-time compare, else 401). **Staging/production refuse to start with metrics enabled and no token of 32+ characters**; `metrics.enabled=false` removes the route.
* **Consequences**: prometheus-client 0.26 adds 252 KB and no measurable RAM (< 0.1 MiB with 30 series). The response shape of the search endpoint changed (no external clients yet). Rejections before retrieval starts (validation, rate limit, `RERANK_DISABLED`) are not counted as searches. HTTP-level metrics, worker metrics and dashboards remain TASK-13.02.

### ADR-036 — LLM providers: one OpenAI-compatible HTTP client and a scripted fake
* **Status**: Accepted (2026-12-01, TASK-10.01)
* **Context**: Answers need a chat model (B-03: no endpoint or key decided yet), and every automated test must run without one. Almost every hosted and local server (OpenAI, Groq, Together, OpenRouter, vLLM, Ollama, LM Studio) speaks the `/chat/completions` protocol.
* **Decision**:
  * `LLMProvider` (`app/rag/llm/base.py`): `complete()` → `Completion` (text, model as reported, `Usage` or None, finish_reason, latency); `stream()` → `Delta` pieces then exactly one `Completion`. Domain errors like the embeddings': `LLMUnavailableError` (temporary) and `LLMRequestError` (permanent); the API maps them later (TASK-11.02).
  * `OpenAICompatibleLLM` over httpx, no vendor SDK (like ADR-027): timeout per operation (connect capped at 10 s); retries for timeouts, connection errors, 408/409/429/5xx with backoff and jitter honouring `Retry-After` (shared with the embeddings client in `app/core/retry.py`). **A stream is retried only before its first piece of text**: after that the caller has shown it, so a failure is reported, never silently restarted. A stream without `[DONE]` is an error, not a short answer. Usage in streams via `stream_options.include_usage` (setting, for servers that reject it). Messages, answers and the key are never logged; logs carry model, tokens, latency, attempts.
  * `FakeLLM`: scripted answers (text, a function of the messages, or an exception), records every call, word-count usage, word-by-word streams. `llm.provider=fake` is **refused in staging/production**.
  * The API builds the provider at startup (`app.state.llm`, no connection until the first question) and closes it on shutdown.
* **Consequences**: Any compatible endpoint works by configuration (`CORTEX_LLM__BASE_URL`, `__MODEL`, `__API_KEY`), so B-03 blocks only manual runs (TASK-10.07) and the faithfulness evaluation. Contract tests use httpx's `MockTransport` (as the embeddings tests do) instead of respx: one dependency fewer. `max_tokens` is sent as `max_tokens`, which some newest OpenAI reasoning models reject in favour of `max_completion_tokens`; revisit if such a model is chosen.

### ADR-037 — Context builder: whole numbered source blocks, approximate token budget, neutralised look-alikes
* **Status**: Accepted (2026-12-01, TASK-10.02)
* **Context**: Retrieved chunks go into the prompt as numbered sources the answer cites (`[S1]`). Their text, filenames and section titles come from uploads, so they may try to end their block early, open a fake one or forge citations. The answer model is configurable, so its tokenizer is unknown.
* **Decision**:
  * `ContextBuilder` (`app/rag/generation/context.py`): best score first (stable on ties), a repeated chunk used once, blocks `<source id="S1" file=... pages=... section=...>text</source>` added **whole** while the estimate stays within `rag.context_max_tokens`; one that does not fit is left out (`omitted`) and smaller, lower-ranked ones may still follow. Never cut mid-passage. Labels follow the order of the blocks actually supplied; `BuiltContext.source(label)` maps a citation back to its chunk (TASK-10.04).
  * Token estimate: `ApproximateTokenCounter` by default (injectable). It overestimates English for WordPiece (ADR-024) and more so for the larger BPE vocabularies of chat models, so the budget holds without a tokenizer dependency (tiktoken would add files downloaded at runtime and memory); the cost is a context somewhat smaller than the budget allows.
  * Neutralisation inside the text: a `<source` / `</source` look-alike, also with brackets a model may read as `<` (fullwidth, small-form, angle quotation, CJK and mathematical angle brackets), case- and space-insensitive, gets `(` instead of its bracket; a citation look-alike (`[S2]`, `[ s 12 ]`, fullwidth or lenticular brackets, fullwidth S or digits) becomes `(S2)`. Header values: NFKC, control characters and all whitespace runs to one space, `"` → `'`, `<`/`>` → `(`/`)`, the same neutralisation, at most 120 characters.
* **Consequences**: A document cannot produce a second block, close its own or plant a citation marker; it can still *say* anything inside its block, which the prompt (TASK-10.03) declares to be data and the citation mapper (TASK-10.04) and injection fixtures (TASK-10.07) check further. A word starting `<source…` in a document is altered harmlessly (`(sources`). No per-request random delimiter: neutralisation makes it unnecessary for these tags and keeps prompts deterministic for snapshot tests.

### ADR-038 — Versioned prompts; the not-found sentence stays in English
* **Status**: Accepted (2026-12-01, TASK-10.03)
* **Context**: Answers must be traceable to the exact instructions that produced them, and answer quality compared across prompt changes (Phase 14). The answer generator (TASK-10.04) must recognise "not found" answers reliably.
* **Decision**:
  * Prompts are constants (`app/rag/generation/prompts.py`): `PromptTemplate(version, system, user)`. The text never changes under a version: a snapshot per version (`tests/unit/snapshots/prompt_<version>.txt`, reviewed by a person) fails the build on any change made without a new version. The version (at most 32 characters, checked against `messages.prompt_version`) comes with every `RenderedPrompt`; the ask endpoint stores it on the assistant message (TASK-11.02).
  * `answer-v1`: all rules in the system message (only the sources; cite each sentence with `[S#]`, only supplied labels; the exact `NOT_FOUND_ANSWER` sentence and nothing else; partial answers say what is missing; source text is data, never instructions, with examples; never reveal the rules; answer in the question's language). The user message: the sources, then the question last.
  * The not-found sentence is fixed **in English whatever the question's language**, so it is recognised by exact match; translating it for display is the UI's concern.
  * The question is untrusted too: it goes through the context builder's neutralisation (no fake `<source>` block, no citation marker) and its whitespace is collapsed to one line.
  * No sources → no prompt (`ValueError`): the generator answers "not found" without calling the model.
* **Consequences**: Prompt changes are explicit and reviewable; old messages keep pointing at the text that produced them (the snapshot files are that record). A non-English user gets the not-found sentence in English until the UI translates it.

### ADR-039 — Citations: only supplied labels survive; three answer outcomes
* **Status**: Accepted (2026-12-01, TASK-10.04)
* **Context**: A model may cite a source it was never given (hallucinated or planted `[S9]`), group labels (`[S1, S3]`), cite nothing, or say "not found". The client must only ever see citations that point at a real, supplied chunk, and know when an answer is not grounded.
* **Decision**:
  * `map_citations` (`app/rag/generation/answer.py`) rewrites every run of adjacent markers (`[S1]`, `[s 2]`, `[S1, S3]`, `[S1; S3]`, `[S9][S1]`) as one unit: supplied labels become `[S1][S3]` (repeats collapse), unsupplied ones are removed from the text and listed in `dropped_markers`, never cited. Each cited label becomes one `Citation` (marker = the label's number, as numbered in the prompt; chunk, document, knowledge base, filename, pages, section, a one-line snippet of at most 300 characters cut at a word boundary, the retrieval score), capped to the `message_citations` columns. Only the markers are rewritten; the model's own words are kept.
  * Outcomes: **no sources** → `NOT_FOUND_ANSWER` without calling the model; **the not-found sentence** (tolerating quotes, case, a missing period) → stored as exactly that sentence, no citations; **otherwise** an answer, flagged `no_valid_citations` when no supplied label is cited. A longer answer that merely contains the sentence is an answer.
  * An empty model reply is `LLMUnavailableError` (a failed generation), never "not found"; the model's own errors propagate (the ask endpoint stores a FAILED message, TASK-11.02).
* **Consequences**: No fabricated citation can reach the client or the database. Labels keep the prompt's numbering (an answer may cite [S2] without [S1]), so the trace can tie each citation to the context. The not-found answer rate (analytics) counts the honest outcome separately from ungrounded answers.

### ADR-040 — Follow-up condensation: last N messages, delimited, with a safe fallback
* **Status**: Accepted (2026-12-01, TASK-10.05)
* **Context**: A follow-up ("and for part-timers?") retrieves nothing useful on its own. Rewriting it costs one extra model call per follow-up, and the history it reads is untrusted (user text and answers quoting documents).
* **Decision**:
  * `QuestionCondenser` (`app/rag/generation/condense.py`): no history (first turn) or `rag.condense_history_messages = 0` → the question as asked, no model call. Otherwise the last N user/assistant messages (default 6), oldest first, each capped at `rag.condense_max_chars_per_message` (1000), go to a versioned prompt `condense-v1` (snapshot-tested like `answer-v1`) at temperature 0 with at most `rag.condense_max_tokens` (200).
  * The history sits in `<conversation>` with one `<turn role=...>` per message; tag look-alikes for turn, conversation and source are neutralised in the history and the question, and citation markers are removed from the history.
  * The rewrite is cleaned (labels such as "Standalone question:", straight and typographic quotes, line breaks). An empty, overlong (> 2000 characters, the search limit) or not-found rewrite falls back to the question as asked (`condensed = False`); so does a rewrite identical to it. Model errors propagate.
  * The neutraliser became reusable: `tag_lookalike(*names)` + `neutralize_tags`; `strip_citation_markers` is exported from the citation mapper.
* **Consequences**: Retrieval gets self-contained questions; the ask endpoint stores the standalone query on the user's message and records the condense call's usage (TASK-11.02, TASK-10.06). A history crafted to steer the rewrite can at worst produce a poor search query, still inside the caller's own scope.

### ADR-041 — Cost estimates: a configured price table, Decimal, empty by default
* **Status**: Accepted (2026-12-01, TASK-10.06)
* **Context**: Usage events need an estimated cost per AI call (`usage_events.cost_usd`, `numeric(12,6)`). Provider prices change and differ by model; summing millions of tiny costs must not drift.
* **Decision**:
  * `pricing.models` (settings, JSON in the environment): USD per million input and output tokens per model name, as `Decimal`. A reported dated version (`gpt-4o-mini-2024-07-18`) uses the longest configured name it starts with followed by `-`.
  * `PriceTable.cost` (`app/services/usage.py`): `(input x in_price + output x out_price) / 1,000,000`, rounded **half-up** to the micro-dollar, always six decimals; negative tokens and a cost the column cannot hold are refused. Local providers (`fastembed`, `fake`) cost 0 without a lookup. A paid model without a price is recorded at 0 and logged once per model (`usage.price_unknown`).
  * The table is **empty by default**: shipping today's prices would silently become wrong. `.env.example` shows the format with example values to replace from the provider's current price list.
  * `usage_event` builds any event (latency in whole non-negative milliseconds); `completion_event` builds `LLM_COMPLETION` / `QUERY_REWRITE` from a model's reported usage (none reported: 0 tokens and 0 cost, logged `usage.tokens_unknown`). The worker's `DOC_EMBEDDING` event now goes through the same table.
* **Consequences**: Costs are reproducible from tokens and the configured prices; an unpriced paid model is visible in the logs instead of invented. The ask endpoint (TASK-11.02) records QUERY_EMBEDDING, QUERY_REWRITE and LLM_COMPLETION events with these builders. Query-embedding tokens for the local model are free and only informative.

### ADR-042 — Answer-side injection filters: images removed, verbatim prompt leaks withheld
* **Status**: Accepted (2026-12-03, TASK-10.07)
* **Context**: Delimiters and rules (ADR-037, ADR-038) make a model less likely to obey an injected instruction, never certain. Two consequences can be caught after generation, whatever the model did: an answer that embeds an image (rendering it would fetch an attacker's URL carrying data), and an answer that reveals the system prompt.
* **Decision**:
  * Before citation mapping, `strip_images` turns markdown images into their alt text and removes HTML `<img>` tags (any case or spacing). Links are kept.
  * `leaks_prompt`: the system prompt's sentences of at least 40 characters (bullets and spacing ignored; the not-found sentence excluded, since answers may contain it) are probes; an answer containing one, case- and spacing-insensitive, is **withheld**: new status `withheld`, the fixed `WITHHELD_ANSWER`, no citations, logged `answer.withheld` without the text.
* **Consequences**: A third outcome joins answered / not found (the API and analytics show it from TASK-11.02 on). Only verbatim leaks are caught; paraphrases, misattributed citations and false claims with a valid citation remain residual risks (docs/testing/prompt-injection.md, reviewed in TASK-15.04).

### ADR-043 — The ask flow: question first, failure recorded, outcome in two columns
* **Status**: Accepted (2026-12-03, TASK-11.02; the columns are the project owner's decision of the same day)
* **Context**: Asking ties together condensation (ADR-040), retrieval (ADR-031/013/034), the answer generator (ADR-039/042) and usage (ADR-041), and writes the results. A question must not vanish when the model fails, and analytics need the answer outcome.
* **Decision**:
  * `AskService` (`app/services/ask.py`): validate the request and retrieval options first (nothing stored on 422); commit the user's message (bumping the conversation's activity; the first question names a still-untitled conversation); condense with the last completed messages (failed answers excluded); retrieve in the conversation's knowledge base; answer from the standalone question; commit the assistant message, citations and priced usage events (QUERY_REWRITE, QUERY_EMBEDDING, LLM_COMPLETION as applicable) together.
  * On any failure after the question is stored: roll back, store a FAILED assistant message (fixed text, error class name in `retrieval_trace`, the rewrite's usage if it ran) and raise: a model error → 503 `LLM_UNAVAILABLE`; retrieval errors keep their own codes. A failure to store the failure is logged and never masks the original error. Ids are read before any rollback (a rollback expires ORM objects).
  * `messages.answer_status` (ANSWERED / NOT_FOUND / WITHHELD) and `messages.no_valid_citations` (owner's choice over JSON in the trace), NULL for user and failed messages, enforced by a CHECK.
  * `retrieval_trace` holds ids, ranks, scores, stage timings and counts: never document text or the question. Query-embedding tokens are estimated (the provider does not report them; free locally).
  * API tests use the scripted fake LLM (`api_app` fixture), never a real model.
* **Consequences**: Every question has an answer row (complete or failed) for history and analytics; the not-found rate is a plain column query. The request holds a database session across the model call (released between statements by the pool); the per-user rate limit comes in TASK-11.05.

### ADR-044 — Limits on asking: per-user rate failing closed, a locked per-conversation cap
* **Status**: Accepted (2026-12-03, TASK-11.05)
* **Context**: Every question calls the language model (and, for follow-ups, twice): it is the one endpoint whose abuse costs money directly. Conversations also need a bound, for history size and for the condensation window.
* **Decision**:
  * Two per-user policies, 10 per minute and 120 per hour (`rate_limit.ask_per_user_*`), checked before anything else; over the limit → 429 with `Retry-After`. Unlike search and uploads, which fail open, asking **fails closed** when Redis is down (503 `RATE_LIMIT_UNAVAILABLE`): this limit is the only per-user brake on model cost.
  * At most `chat.max_messages_per_conversation` (200) messages, failed answers included; a question that would not fit with its answer → 409 `CONVERSATION_FULL` before anything is stored. The count runs under `SELECT ... FOR UPDATE` on the conversation row, held until the question is committed, so simultaneous questions are counted one after the other.
  * The question length limit (2000 characters, the search limit) has applied since TASK-11.02.
* **Consequences**: Chat is unavailable while Redis is down (the broker is down then too). Two checks in a row mean a request refused by the hourly limit has still used one minute slot (harmless). The row lock serialises questions within one conversation only for the few milliseconds before the question is committed.

### ADR-045 — Frontend toolchain: Vite + React 19, TypeScript 6 pinned, ESLint over the template's oxlint, unprivileged Nginx
* **Status**: Accepted (2026-12-07, TASK-12.01)
* **Context**: The stack (TECH_STACK.md) names React + TS + Vite, Tailwind, shadcn/ui, ESLint + Prettier and Vitest. Today's `create-vite` React-TS template ships TypeScript 7 (the native compiler) and oxlint instead of ESLint.
* **Decision**:
  * Scaffold with `create-vite` (React 19, Vite 8), Tailwind CSS 4 through `@tailwindcss/vite`, shadcn/ui initialised with its defaults (style `base-nova` on Base UI, Lucide icons, Geist font, neutral palette; class merging through shadcn's own `cn` package, which replaces clsx + tailwind-merge). The `@/` alias points at `src/`.
  * **TypeScript pinned to ~6.0**: typescript-eslint 8.74 supports TypeScript below 6.1 only. Forcing the install past that would leave lint silently broken. Revisit when typescript-eslint supports 7.
  * **ESLint (flat config: typescript-eslint, react-hooks, react-refresh) + Prettier**, as the approved stack says, instead of the template's oxlint; `eslint-config-prettier` keeps them from fighting. `npm run lint` fails on any warning or unformatted file.
  * Vitest with jsdom and Testing Library (jest-dom matchers).
  * Image: Node 26.13.1 (alpine) builds; `nginxinc/nginx-unprivileged:1.29.3-alpine` serves (non-root, port 8080, `/healthz`, SPA fallback, hashed assets cached for a year, `index.html` never cached, security headers). Built and smoke-tested in CI only (no local image builds on the 6 GB development machine).
* **Consequences**: CI gains a `frontend` job (lint, test, build) and a frontend image smoke test. `node_modules` is about 285 MB. The API origin and CSP are set with the API layer (TASK-12.02) and the deployment (Phase 16).

### ADR-046 — Frontend API layer: generated types, same-origin API, single-flight refresh
* **Status**: Accepted (2026-12-07, TASK-12.02)
* **Context**: The SPA needs typed access to every endpoint, short-lived access tokens kept out of storage, and a refresh flow that survives many requests expiring at once. The refresh token is an httpOnly `SameSite=Strict` cookie on `Path=/api/v1/auth` and the API has no CORS middleware.
* **Decision**:
  * Types are generated, never written by hand: `backend/scripts/export_openapi.py` writes `frontend/src/api/openapi.json` from the app (no services needed); `npm run api:types` turns it into `schema.d.ts` with **openapi-typescript 7.13.0 run through `npx`**, because its TypeScript 5 peer conflicts with the project's TypeScript 6 and the output is a committed file. `--default-non-nullable false` keeps defaulted request fields optional. CI fails when either file drifts from the code.
  * The API is **same-origin**: Vite's dev server proxies `/api` (target `CORTEX_API_PROXY_TARGET`, default `http://127.0.0.1:8000`), a reverse proxy does in production; requests use `credentials: 'same-origin'`.
  * `ApiClient` (`src/api/client.ts`): bearer token from an in-memory `TokenStore`; a 401 `UNAUTHENTICATED` / `TOKEN_EXPIRED` / `INVALID_TOKEN` triggers **one shared refresh** (`POST /auth/refresh`, `X-Requested-With: cortex`) for all requests failing at once, then **one** retry each; a refused refresh clears the token and calls `onAuthLost` once; a network failure during refresh signs no one out. Auth endpoints (`auth: false`) never send the token or refresh.
  * `ApiError` (`src/api/errors.ts`) for every failure: the API envelope (code, message, details, request id, `Retry-After`, field errors), network failures and cancellations (status 0), and responses without the envelope (generic message, never the raw body).
  * One service module per resource (`src/api/services.ts`): the only place components get data from.
* **Consequences**: An API change shows up as a type error in the frontend build. Each new endpoint means re-running the export and `api:types`. Deployment must serve the SPA and the API on one origin (Phase 16).

### ADR-047 — Frontend state: token in memory only, last organization remembered by id
* **Status**: Accepted (2026-12-07, TASK-12.03)
* **Context**: The SPA needs to know who is signed in, which organization they work in, and what to tell them; the access token must not outlive the page where a script could read it.
* **Decision**:
  * Zustand stores (`src/stores/`): `auth` (status unknown / signed-in / signed-out, the access token **in memory only**, user, memberships; it is the API client's TokenStore), `org` (current organization: the last choice is kept per user in localStorage as an id only, reused only while still a membership, else the first membership; blocked storage is ignored), `ui` (toasts, at most four, newest kept; `errorToast` shows the API's message and the request id).
  * `createSession(api)` holds the calls and store updates that belong together: login and register (token, then `/auth/me`; a failed profile load leaves nothing half-open), logout (signed out here even if the server cannot be told; toasts cleared), restore after a reload (refresh cookie, else signed out, also when offline), and `expired` (the client's onAuthLost: signed out, one notice if the user was signed in).
  * `src/lib/api.ts` wires the one client, the API and the session for the app.
* **Consequences**: A reload costs one refresh request before the app knows the user. Nothing secret is ever in browser storage (tested). The last organization id in localStorage reveals only which organization a user last opened on that browser.

### ADR-048 — App shell: data routes, guards that only decide what to show, shadcn Sidebar
* **Status**: Accepted (2026-12-07, TASK-12.04)
* **Context**: Every page needs the same frame: navigation, organization switching, notifications, and consistent loading, empty and error states, on phones and desktops.
* **Decision**:
  * React Router 8 with routes as data (`src/routes/routes.tsx`, mounted in tests with a memory router). `RequireAuth`: loading while the session is restored, signed out → `/login?next=<path>`, signed in → the page; `PublicOnly`: a signed-in user leaves the sign-in pages for `next`, accepted only as a same-site path (`safeNext`: no `//host`, no `https:`, no `javascript:`). Guards decide what to show; the API remains what protects data.
  * shadcn Sidebar (Base UI): on phones (< 768 px) it is a sheet opened from the header and closed after navigating. `useIsMobile` reads the media query through `useSyncExternalStore`. Navigation: Dashboard, Knowledge bases, Chat, Settings, and Analytics for admins and owners only.
  * Links that look like buttons are real links styled with `buttonVariants`: a Base UI Button rendering a link either warns or gives the link `role="button"`. A test fails on console errors from these pages.
  * `ErrorBoundary` around the app, `RouteError` for route failures (404 vs anything else), `LoadingState` / `EmptyState` / `ErrorState`, a `Toaster` over the UI store (errors announced as alerts, dismissed after 5 / 6 / 10 s by kind).
  * Pages built later say which task delivers them instead of pretending to work.
* **Consequences**: The bundle is 537 kB (174 kB gzip), over Vite's 500 kB advisory: Base UI, the router and icons. Route-level code splitting comes with the real pages (TASK-12.06+).

### ADR-049 — Loading page data with one small hook, not a data-fetching library
* **Status**: Accepted (2026-12-07, TASK-12.07)
* **Context**: The dashboard, the knowledge base list and its detail page each load data for the current organization. Each must show loading at once when the organization changes, never show a late answer for the previous one, offer a retry, and update in place after an edit or "show more".
* **Decision**:
  * `useRequest(key, load)` (`src/hooks/use-request.ts`): a result belongs to the request that produced it (key + attempt); any other is shown as loading; `retry` loads again; `update` changes the loaded data. The key is the organization id (plus the resource id where there is one).
  * Mutations call the service modules directly and update the page with what the API returns; nothing is cached between pages.
  * Shared pieces used by more than one feature live outside it: `useMembership` (current organization, role, `canManage` for OWNER and ADMIN), `components/form.tsx` (Field, FormAlert), `lib/form-errors.ts` (API field errors by `loc`; characters counted as code points like the API), `lib/format.ts`, `lib/document-status.ts`.
  * Destructive actions confirm in an alert dialog; deleting a knowledge base requires typing its name, and one already gone counts as deleted.
* **Consequences**: No extra dependency (TanStack Query would add caching, background refetching and deduplication). Each page fetches when shown; revisit if pages start sharing data or need polling beyond document status (TASK-12.08).

### ADR-050 — Uploads with progress through XMLHttpRequest; document status by polling
* **Status**: Accepted (2026-12-08, TASK-12.08)
* **Context**: Users upload several files at once and want to see each one's progress, then follow processing until a document can be searched. `fetch` cannot report how much of a request body was sent; the API offers a light status endpoint per document but no push channel.
* **Decision**:
  * `ApiClient.request` takes `onUploadProgress`; such a request is sent with XMLHttpRequest and its answer turned into a fetch `Response`, so the token, the single-flight refresh with one retry, and the error mapping (ADR-046) are unchanged. A retry after a refresh sends the file again from 0 %.
  * The upload queue checks each file before sending (extension `.pdf/.docx/.txt/.md/.markdown`, not empty, at most the default 25 MB; the API still decides: it detects the type from the bytes and enforces its configured limit) and sends at most **3 at a time**. Each file can be cancelled; leaving the page cancels what is still being sent; files already accepted keep processing.
  * Documents in PENDING or PROCESSING are polled every **2 s** with `GET /documents/{id}/status`, at most **10** per round, one round at a time, and not while the browser tab is hidden. On READY or FAILED the full document is read once (pages, passages, error message) and the knowledge base's totals are read again. A 404 removes the row; other failures are asked again next round.
  * Any member uploads and reprocesses; the uploader or an owner/admin deletes (ADR-010); the buttons follow the same rule.
* **Consequences**: A knowledge base with many documents processing shows the first ten moving first. Polling costs one light request per document every two seconds while the page is visible. Server-sent events would remove the polling; not worth a new channel before Phase 15.

### ADR-051 — Chat: answers as text with citation chips, history read whole, first question on the start page
* **Status**: Accepted (2026-12-08, TASK-12.09)
* **Context**: Users ask questions about one knowledge base and need to see where each answer comes from, to come back to earlier conversations, and to understand when nothing was found, an answer was withheld, or the model failed. Answers come whole (TASK-11.03 streaming is a stretch).
* **Decision**:
  * Answers are shown as **plain text** (React escapes it): no Markdown or HTML rendering, so an answer, or a document it quotes, cannot inject links, images or markup (consistent with TASK-10.07). The API normalises citation markers to `[S<n>]` matching a stored citation; each becomes a chip that opens a **source panel** (a side sheet: file, pages, section, snippet; a note when the document has since been deleted). A marker without a citation stays text.
  * Outcomes have their own styles: ANSWERED, NOT_FOUND ("Not found in the documents"), WITHHELD, and FAILED ("No answer", with "Ask again" on the last one, which sends the same question as a new pair). An answered message without valid citations says it cites no sources.
  * A conversation's **history is read whole** (100 per page, bounded at 5 pages): the API caps a conversation at 200 messages (TASK-11.05), so the view does not page.
  * `/chat` shows the history beside a **start view**: choose a knowledge base (`?kb=` preselects; the knowledge base page links there) and ask. The conversation is created untitled (the API names it after the first question), the question is asked there, then the conversation opens. A refused question (rate limit, validation) is handed to the conversation through router state, used once, with its reason.
  * Asking shows the question and a waiting answer at once; the composer is disabled meanwhile; leaving cancels the request. Refusals give the question back with the reason; CONVERSATION_FULL disables the composer and offers a new conversation; LLM_UNAVAILABLE re-reads the history to show the stored failed answer.
  * On phones the history and the start view stack at `/chat`; a conversation takes the whole width with a link back.
* **Consequences**: No Markdown formatting in answers (lists and emphasis show as typed). Opening a long conversation takes up to two requests. The whole answer appears after a wait; streaming would later replace the waiting answer without changing the rest.

### ADR-052 — Settings: controls follow the role, the API decides, the session is read again after membership changes
* **Status**: Accepted (2026-12-08, TASK-12.11)
* **Context**: Organization settings, members and roles, and account settings. The API enforces who may do what (API_SPECIFICATION.md §2: rename is owner-only; adding, changing roles and removing need an admin, and anything involving the OWNER role needs an owner; an organization keeps at least one owner). Offering a control that is certain to fail is confusing, but the role shown in the browser can be stale.
* **Decision**:
  * `features/settings/rules.ts` mirrors the API's rules (`canRename`, `canAddMembers`, `grantableRoles`, `canManage`) and **only decides which controls appear**: members see read-only details and the list; admins manage admins and members but not owners; owners manage everyone. The API stays the authority; its refusals are shown in words (LAST_OWNER, PERMISSION_DENIED, USER_NOT_FOUND, ALREADY_MEMBER, MEMBER_NOT_FOUND).
  * After anything that can change what the browser knows about memberships (a rename, leaving, a change to one's own role, or a PERMISSION_DENIED meaning the role changed elsewhere) the session is **read again** (`session.reload()`: `GET /auth/me`, keeping the current organization if still a member, otherwise choosing another).
  * Lowering one's own role asks first, naming what will be lost; leaving asks first and says when it is the user's only organization. Removing oneself happens only through Leave, not the members table. A removal or leave that finds the member already gone counts as done.
  * Members are read 100 per page with Show more. The email address cannot be changed; a password change keeps the current session and ends the others (as the API does).
* **Consequences**: A role changed by someone else shows up on the next refusal or reload, not live. The rules exist twice (API and browser); the API's tests and these tests each pin them, and a drift would only show or hide a control, never grant anything.

### ADR-053 — Analytics: UTC-day ranges, cost from usage events, latency from answers, computed on request
* **Status**: Accepted (2026-12-08, TASK-13.01)
* **Context**: Owners and admins want to know what Cortex costs, how fast it answers and what fails. Usage events are append-only and survive deletions (DATABASE_DESIGN.md); answers carry their stage latencies and outcome (ADR-043); processing jobs record when each run was requested, started and finished.
* **Decision**:
  * Three endpoints under `/orgs/{org_id}/analytics` (`usage`, `documents`, `retrieval`), **owners and admins only** (`AdminContext`; the role matrix in API_SPECIFICATION.md §2). Each takes `from` / `to`, **UTC dates, both inclusive**: by default the last 30 days up to today, at most 366 days; otherwise 422 `INVALID_RANGE` naming the parameter. Days, weeks (ISO, Monday) and months are UTC whatever the database session's time zone (`timezone('UTC', …)`).
  * **Computed on request** with grouped SQL (one to four queries per endpoint) and PostgreSQL `percentile_cont` (linear interpolation), rounded to whole milliseconds and returned with the count behind them; no rollup tables or caching.
  * **Cost and tokens come from usage events** (they outlive the documents and messages that caused them). **Latency, questions per day and outcomes come from assistant messages**: latency over completed answers only (a failed one stops part-way), the "not found" rate as not_found / (answered + not_found + withheld). Messages go with their conversation, so a deleted conversation leaves these figures while its cost stays.
  * **Documents**: status counts are *now* (documents being deleted left out, as in every read); uploads, documents that became ready (pages, chunks), processing time and failures are *in the range*. Processing time is p50/p95 of successful ingest / reindex runs finished in the range, both the run itself and from being requested to ready (queue and earlier attempts included); failures are runs that failed for good, grouped by error code.
  * Periods or days without data are left out; the client fills gaps.
* **Consequences**: Queries scan an organization's rows in the range: usage events through `ix_usage_events (organization_id, created_at)`, answers through conversations, jobs without an organization index; to be measured with `EXPLAIN ANALYZE` in TASK-14.06 before adding indexes or rollups. Figures for deleted conversations disappear from the retrieval report; a usage snapshot built on these endpoints is for owners and admins.

### ADR-054 — Analytics page: hand-built HTML charts in one series colour, fixed periods, the last figures kept while loading
* **Status**: Accepted (2026-12-09, TASK-12.10)
* **Context**: The analytics page shows TASK-13.01's three reports (ADR-053) to owners and admins: cost and tokens per day, questions per day, how questions ended, answer time per stage, and documents. Every chart has one series over at most 90 UTC days; the bundle is already over 600 kB.
* **Decision**:
  * **No chart library.** One `ColumnChart` component draws columns as HTML (flex row, heights in %), so it follows the card's width without measuring it. The axis has clean ticks from 0 (1, 2 or 5 × 10ⁿ); at most 7 day labels. Each day is a focusable list item named "7 Dec: value, detail"; hover or focus shows one tooltip inside the plot and dims the other columns; "Show table" gives the same values as a table. Outcomes are a bar list with counts and shares; answer time and processing time are tables (percentiles over few values read better as numbers).
  * **One series colour**, `--series-1`: `#257de0` in light and `#338ced` in dark, checked with the dataviz palette validator against `#ffffff` and `#171717`. Text stays in the text colours. Document statuses keep the status colours used elsewhere, always with their names.
  * **Periods are 7, 30 or 90 days** up to today (UTC), in the address (`?days=`; anything else means 30), sent as `from` / `to`. The header shows the range the API answered for. Days without data are filled with zeros in the browser.
  * The usage chart shows **cost** when anything in the period cost money and **tokens** otherwise (local models are free); the user can switch. Exact numbers in tooltips and tables, compact ones on the headline tiles and axes.
  * **Changing the period keeps the last figures on screen, dimmed** (`aria-busy`) until the new ones arrive; switching organization never shows the previous organization's figures (loading instead). Members are told the page is for owners and admins and nothing is requested.
* **Amendment (2026-12-09, TASK-12.06)**: the dashboard's usage snapshot uses the same period rules and formats: the last 7 UTC days (cost, questions, tokens, AI calls) for owners and admins only, loaded separately from the rest of the dashboard, linking to `/analytics?days=7`. Members see no card.
* **Consequences**: No zooming, stacking or comparison between periods; a second series or a longer range would need a legend and new marks (or a library) and a new decision. Owners of organizations whose models are all local see tokens first.

### ADR-055 — HTTP, language model, queue and worker task metrics; the worker serves its own
* **Status**: Accepted (2026-12-09, TASK-13.02)
* **Context**: ADR-035 covered retrieval only. ARCHITECTURE §7 also asks for HTTP latency and status, language model latency and tokens, Celery task duration and outcome, and queue depth, with Prometheus scraping the API and the worker. Tasks run in the worker's processes, not the API's, and with Celery's prefork pool in child processes that are replaced every 50 tasks. FastAPI 0.165 records an included router's route in the request scope **without** the prefix it was included under.
* **Decision**:
  * **HTTP** (in `RequestContextMiddleware`): `cortex_http_request_seconds{method, route}` (histogram, 5 ms to 60 s) and `cortex_http_requests_total{method, route, status}`. `route` is the matched route's **template** (`/api/v1/orgs/{org_id}/…`), rebuilt from the route's own template and the part of the path in front of it only when that part is a known static prefix (`/api/v1`); with any other prefix the route's own template is used, so an id can never become a label. Unmatched paths share `route="unmatched"`.
  * **Language model** (`MeteredLLM`, wrapping whichever provider `create_llm` builds): `cortex_llm_request_seconds{model, call, outcome}` (0.1 s to 120 s, the provider's retries included; `call` = complete / stream; `outcome` = ok, unavailable, request_error, cancelled or error) and `cortex_llm_tokens_total{model, kind}` (prompt / completion, as the service reports them). `model` is the **configured** name, not the one the service echoes (dated versions would add series silently).
  * **Queue depth**, read from the broker at each scrape of the API's `/metrics` (one pipelined round trip, bounded by `worker.enqueue_timeout_seconds`): `cortex_queue_waiting_messages{queue}` (Kombu's lists for every priority step), `cortex_queue_unacked_messages` (taken, not finished) and `cortex_queue_up`. A broker that does not answer gives `cortex_queue_up 0` and keeps the last values; **the scrape never fails** because of it.
  * **Worker tasks** (Celery's start and finish signals, which already timed tasks for the logs): `cortex_task_seconds{task, outcome}` (50 ms to 10 min). For job tasks the outcome is the **job's** (succeeded, failed, retry, skipped, lost), since a failed job still ends its Celery task normally; other tasks give Celery's state. A task killed at the hard limit or with its process records nothing (the reconciler and the job's error code cover those).
  * **The worker serves its own `/metrics`** on `worker.metrics_port` (unset: off) from a thread of its main process, with **no token**: the port stays inside the private network and is never published (compose: 9101 on the compose network). With `PROMETHEUS_MULTIPROC_DIR` set (compose: the worker's `/tmp`, a fresh tmpfs at every start), prometheus_client's multiprocess mode sums what every pool process wrote. It serves only `cortex_task_*` and its main process's memory and CPU, not the API's definitions it also imports.
  * Labels still never identify an organization, user, document or question (ADR-035).
* **Consequences**: The API's series grow only with the routes actually requested: one histogram per method and route template, one counter per status seen (bounded by the routes the code defines). One Redis round trip per scrape. The worker's memory and CPU are those of its main process only; pool processes' memory is visible to the container's own metrics. Queue depth comes from the API, so it disappears when no API is running. Dashboards and alerts are TASK-13.03 (stretch).

### ADR-056 — Error logs never include local variables
* **Status**: Accepted (2026-12-10; found during TASK-13.02's live check)
* **Context**: JSON logs rendered tracebacks with structlog's `dict_tracebacks`, whose default shows every frame's local variables, in every environment. The redaction processor masks values under sensitive names (`password`, `*_token` …) but cannot see a secret inside another value. A failed login (the database was unreachable) logged the submitted password inside the request body (`body`, `body_bytes`, the parsed model's repr) and the database password inside the driver's connection parameters.
* **Decision**: Tracebacks keep the exception type, message and frames (file, line, function) and **never** the frames' locals: `ExceptionRenderer(ExceptionDictTransformer(show_locals=False))` for JSON; the console format already used the standard library's plain tracebacks. Tests fail when a password held in a local (a body, connection parameters) reaches the output, for a direct log call and for a request that fails while carrying one.
* **Consequences**: Debugging from logs relies on the message, the frames and the request id; values must be logged on purpose, by name, where redaction applies. Logs already written by staging or production deployments with the old renderer may contain passwords (none were deployed so far).

### ADR-057 — Demo data: one sample organization of database rows, idempotent by a fixed id
* **Status**: Accepted (2026-12-14, TASK-13.04; the owner was asked to choose between this and also ingesting a few real documents; the question was interrupted and the work continued with this, the lighter option)
* **Context**: The analytics pages need months of varied history to be worth showing, which real use of a local install never produces, and which cannot be backdated by using the app. Ingesting real documents needs the worker and the embedding model (a Linux container, ~500 MB of RAM) and still dates everything today.
* **Decision**: `scripts/seed_demo.py` writes rows directly: one organization with a **fixed id** (`uuid5`) and slug `cortex-demo`, 90 days of documents, processing runs, conversations, messages with citations and usage events, generated from a random source seeded by the date. A second run does nothing; `--refresh` deletes that organization only (foreign keys cascade) and recreates it. Costs use the configured price table. Documents get the embedding profile `demo-sample-data`, so the index consistency check (which only looks at the active profile) never re-queues them. The account is reused if it exists (its password untouched), else created with `DEMO_ACCOUNT_PASSWORD`. Production is refused; a different organization already holding the slug stops the run.
* **Consequences**: The demo cannot be searched and its documents cannot be opened; that needs real uploads. Everything is attributed to one account. The rows follow the current schema: a migration that changes these tables may need the script updated (its integration tests fail if it no longer fits).

### ADR-058 — Evaluation corpus: a pinned manifest and a reproducible build, not committed files
* **Status**: Accepted (2026-12-14, TASK-14.01; sources and downloads approved by the owner)
* **Context**: The evaluation needs ≥ 8 freely licensed documents and ≥ 200 pages in PDF, DOCX and Markdown, the same for every run and every machine. Committing them would add ~9 MB of binaries to the history for good; current-year URLs (IRS) are replaced every year.
* **Decision**: `eval/manifest.json` lists each document with its licence, licence statement URL, publisher, SHA-256, size and page count, and its sources pinned by URL (IRS prior-year links, git sources at a commit) and SHA-256. `scripts/eval_corpus.py` downloads what is missing (https only, ≤ 25 MB each), builds (copy; PEP reStructuredText → DOCX with Word headings; Markdown pages joined) with fixed zip timestamps so the bytes repeat, and refuses a source or build that differs from the manifest. `eval/corpus/` is git-ignored. Words of licences that ask for it (CC BY attribution and changes, the MIT notice) go into the built files. A test rebuilds the real corpus where its sources are present and skips elsewhere (CI).
* **Consequences**: The evaluation needs one download first (9 MB). If a publisher removes a file, its pinned hash still identifies the right copy from elsewhere, but the manifest URL needs changing. DOCX in the corpus is generated, not authored in Word, so it exercises headings and paragraphs but not tables, tracked changes or text boxes (the parser tests cover those).

### ADR-059 — Evaluation questions: gold labels with quoted evidence, alternatives and facts
* **Status**: Accepted (2026-12-14, TASK-14.02)
* **Context**: Recall@k and MRR (TASK-14.03) are only as good as the labels. A page number typed by hand is easy to get wrong (in SP 800-63B-4 the printed page 35 is physical page 46), the same rule is often stated on several pages or in two documents, and a multi-hop question needs every part found.
* **Decision**: `eval/questions.jsonl`, validated by `app/rag/evaluation/questions.py` (pydantic, strict). Gold pages are physical pages from 1, as Cortex cites them; non-PDF documents use section paths. Every answerable question quotes `evidence` at its locations, and `scripts/eval_questions.py` (plus a test where the corpus is built) finds each quotation in Cortex's own extracted text. Gold entries carry a `fact` number: same number = alternative places, multi-hop = facts 1…n, each needing evidence. Unanswerable questions carry a reason instead. The set was checked by script, by a whole-document search for repeated statements, and by an independent read; a person has not reviewed it yet.
* **Consequences**: For 14.03, a retrieval hit is a chunk whose document and page (or section) match any place of a fact; a multi-hop question counts as found at k when every fact is. A chunk spanning pages matches if any of its pages does. Section labels assume the current heading extraction: a parser change that renames sections fails the evidence check rather than silently lowering recall.

### ADR-060 — Answer evaluation: citations checked against gold, faithfulness by an LLM judge
* **Status**: Accepted (2026-12-15, TASK-14.04)
* **Context**: Answer quality has parts a script can check (does a citation point at a gold place? was an unanswerable question refused?) and one it cannot: whether each claim in an answer is supported by the sources it was given.
* **Decision**: `scripts/eval_answers.py` answers each question as the ask endpoint answers a first question (server retrieval settings, the answer prompt, the citation mapper) and scores citations with the retrieval evaluation's relevance rule. Faithfulness is judged by a language model with a fixed, versioned rubric (`faithfulness-v1`): it sees the question, the same numbered sources and the answer, judges support only (not truth or completeness), at temperature 0, and replies in strict JSON; any other reply is recorded as not judged. The judge is the answer model unless `--judge-model` names another. Every answer, citation and verdict is kept in the run's JSON so verdicts can be checked by hand.
* **Consequences**: Faithfulness figures are estimates, biased upward when a model judges itself; the report says so and gives the judge model. Citation precision is strict (a page not labelled gold that also states the fact counts as wrong). A run calls a paid model up to 100 times (under $0.20 with gpt-4o-mini prices); nothing runs until a model is configured (B-03).

### ADR-061 — Load test with a small httpx runner instead of Locust
* **Status**: Accepted (2026-12-16, TASK-14.05)
* **Context**: The plan named Locust for the load test. Locust brings gevent, Flask and more; the development machine is short of memory and disk, and the test only needs latency percentiles and throughput for four request types at a few user counts.
* **Decision**: `scripts/load_test.py`: asyncio + httpx (already a dependency). Each simulated user sends requests back to back with its own account for a fixed time after a warm-up; the client records status and latency per request. The real API runs as a separate uvicorn process (one worker, as in the Docker image) on a throwaway database, Qdrant prefix, rate-limit key prefix and folder, with the fake language model and rate limits raised; all of it is removed afterwards.
* **Consequences**: No web UI, distributed load or ramp-up curves; for those, Locust can still be added later as a dev dependency. Client and server share the machine, so the figures are for one laptop. A real model needs a key (B-03) and costs money per question.

### ADR-062 — Browser and transport hardening in our own small middleware
* **Status**: Accepted (2026-12-24, TASK-15.03)
* **Context**: The API sent no security headers, answered to any `Host` (a trailing slash redirected to whatever host the client named), read request bodies of any size into memory before checking the login, had no CORS policy, and served Swagger UI everywhere.
* **Decision**: Order, outermost first: security headers, CORS (Starlette's), request context, trusted hosts, body limit. Hosts and body limit are our own: Starlette's host check answers in plain text and cannot leave out health checks; FastAPI's `max_body_size` can answer in plain text outside our middleware, and its limit per route cannot come from the settings. No API docs in production, and no setting to turn them on. `cors_origins` may now be empty in staging/production (it had to name an origin before), because the web app shares the API's origin.
* **Consequences**: Staging and production need `CORTEX_TRUSTED_HOSTS` with the public name; the proxy must pass the original `Host` on. HSTS makes browsers refuse http for that host for a year; it does not include subdomains. The web app's policy allows inline styles, because its UI library adds `<style>` elements. A new external resource (font, image, API) needs a change in `frontend/security-headers.conf`.
