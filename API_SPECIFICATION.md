# Cortex — API Specification (v1)

> Status: **PROPOSAL — awaiting approval** (TASK-00.05). The generated OpenAPI document (`/api/v1/openapi.json`) becomes the authoritative contract once implemented; this file records intent and any requirement not obvious from the schema.

## 1. General conventions

* Base path: `/api/v1`. JSON (`application/json`) unless stated. Field names `snake_case`. Timestamps ISO-8601 UTC.
* Auth: `Authorization: Bearer <access_token>` on every endpoint except register/login/refresh/health.
* Tenant scope: org-owned resources live under `/orgs/{org_id}/…`. The server verifies the caller's membership in `org_id`; a non-member receives **404** for every org-scoped route (existence is not disclosed).
* **Success responses**: a single resource is returned as the object itself; lists are returned as
  ```json
  { "items": [ ... ], "next_cursor": "eyJjIjoi...", "has_more": true }
  ```
  Query params: `limit` (1–100, default 20), `cursor` (opaque). Keyset pagination — stable under concurrent inserts.
* **Error responses** (all non-2xx):
  ```json
  { "error": { "code": "DOCUMENT_DUPLICATE", "message": "This file already exists in the knowledge base.",
               "details": { "existing_document_id": "..." }, "request_id": "01J..." } }
  ```
  Validation errors use `code: "VALIDATION_ERROR"` with `details.fields = [{loc, msg}]`. Internal errors never leak stack traces or SQL.
* Every response carries `X-Request-ID` (echoed if the client sent a valid one, otherwise generated).
* Rate limits return `429` with `Retry-After`.

### Status codes used
`200` OK · `201` Created · `202` Accepted (async processing started) · `204` No Content · `400` malformed · `401` unauthenticated/expired token · `403` authenticated member lacking role · `404` not found or not visible to caller · `409` conflict (duplicate, last owner) · `413` file too large · `415` unsupported file type · `422` validation · `429` rate limited · `503` dependency unavailable (readiness, LLM down).

## 2. Roles

| Capability | MEMBER | ADMIN | OWNER |
|---|:-:|:-:|:-:|
| View org, KBs, documents | ✓ | ✓ | ✓ |
| Chat (own conversations) | ✓ | ✓ | ✓ |
| Upload / reprocess documents | ✓ | ✓ | ✓ |
| Delete documents | own uploads | ✓ | ✓ |
| Create / update / delete KBs | | ✓ | ✓ |
| View org usage analytics | | ✓ | ✓ |
| Debug search endpoint | | ✓ | ✓ |
| Add/remove MEMBER/ADMIN | | ✓ (not owners) | ✓ |
| Change roles incl. OWNER, update/delete org | | | ✓ |

The "member may upload" default is a product decision recorded in DECISIONS.md (ADR-010) and is a single config point if you prefer ADMIN-only uploads.

## 3. Endpoints

### Health (no auth)
| Method | Path | Description |
|---|---|---|
| GET | `/health/live` | Process is up. Always 200 if serving. |
| GET | `/health/ready` | Checks PostgreSQL, Redis, Qdrant. 200 or 503 with per-dependency status. |

### Authentication
| Method | Path | Body | Response | Notes |
|---|---|---|---|---|
| POST | `/auth/register` | `{email, password, full_name, organization_name?}` | 201 `{user, organization, access_token, token_type, expires_in}` + refresh cookie | Creates user + organization + OWNER membership in one transaction (default org name "<full_name>'s workspace"; slug made unique with a 6-hex suffix). Password policy (ADR-021) → 422 `PASSWORD_POLICY`. Duplicate email (any case, race-safe) → 409 `EMAIL_TAKEN`. Over 5/hour per IP → 429 `RATE_LIMITED` + `Retry-After`; Redis unavailable → 503 `RATE_LIMIT_UNAVAILABLE`. |
| POST | `/auth/login` | `{email, password}` | 200 `{access_token, token_type, expires_in}` + refresh cookie | Unknown email, wrong password and deactivated account all → 401 `INVALID_CREDENTIALS` with identical message and timing. Upgrades outdated password hashes. Over 10/min per IP or 5/min per account (email, any case/spacing; even the correct password is refused while locked) → 429 `RATE_LIMITED` + `Retry-After`; Redis unavailable → 503 `RATE_LIMIT_UNAVAILABLE`. |
| POST | `/auth/refresh` | — (cookie) | 200 `{access_token, token_type, expires_in}` + rotated cookie | Requires header `X-Requested-With: cortex`, otherwise 403 `CSRF_CHECK_FAILED`. No/unknown/reused token → 401 `INVALID_REFRESH_TOKEN` (reuse revokes the whole family, ADR-022); expired → 401 `REFRESH_TOKEN_EXPIRED`. |
| POST | `/auth/logout` | — (cookie) | 204 | Revokes the token family and clears the cookie. Idempotent; works without a cookie. |
| GET | `/auth/me` | — | 200 `{user, memberships: [{organization, role}]}` | 401 `UNAUTHENTICATED` (no token), `TOKEN_EXPIRED`, or `INVALID_TOKEN` (bad token, or user deleted/deactivated since issue). |
| PATCH | `/auth/me` | `{full_name}` | 200 `{user, memberships}` | Account settings. |
| POST | `/auth/me/password` | `{current_password, new_password}` | 204 | Wrong current password → 422 `INVALID_CURRENT_PASSWORD` (field `current_password`); new password checked against the policy. Revokes all *other* sessions; the session sending its refresh cookie stays signed in. Over 10 attempts/hour per user → 429. |

### Organizations & members
| Method | Path | Role | Description |
|---|---|---|---|
| GET | `/orgs` | any | The caller's organizations with their role, oldest membership first. Keyset paginated. |
| POST | `/orgs` | any | `{name}` → 201; the caller becomes OWNER; unique slug from the name. Over 10/hour per user → 429. |
| GET | `/orgs/{org_id}` | MEMBER | `{id, name, slug, created_at, role}` (`role` = the caller's). |
| PATCH | `/orgs/{org_id}` | OWNER | `{name}`; the slug does not change, so links stay valid. |
| DELETE | `/orgs/{org_id}` | OWNER | Async delete (stretch — see plan). |
| GET | `/orgs/{org_id}/members` | MEMBER | `{user_id, email, full_name, role, joined_at}`, oldest first, keyset paginated. |
| POST | `/orgs/{org_id}/members` | ADMIN | `{email, role=MEMBER}` adds an **existing, active** user → 201. Unknown or inactive → 404 `USER_NOT_FOUND`; already a member → 409 `ALREADY_MEMBER`; only an OWNER may add with role OWNER (403). Email invitations are out of MVP scope. Over 30/hour per user (all their organizations together) → 429. |
| PATCH | `/orgs/{org_id}/members/{user_id}` | ADMIN | `{role}`. ADMIN manages MEMBER/ADMIN; only OWNER may grant OWNER or change an owner (403 `PERMISSION_DENIED`). Demoting the last OWNER → 409 `LAST_OWNER`. Non-member target → 404 `MEMBER_NOT_FOUND`. |
| DELETE | `/orgs/{org_id}/members/{user_id}` | ADMIN, or self | 204. Anyone may leave; ADMIN removes MEMBER/ADMIN; only OWNER removes an owner. The last OWNER cannot leave (409 `LAST_OWNER`). Removing a member deletes their private conversations in that org (ADR-020). |

All membership changes lock the organization row and re-read the actor's current role, so concurrent changes cannot leave an organization without an owner (tested with forced interleavings).

### Knowledge bases
| Method | Path | Role | Description |
|---|---|---|---|
| POST | `/orgs/{org_id}/knowledge-bases` | ADMIN | `{name (1–200, trimmed), description? (≤ 2000), chunk_size_tokens? (64–2048, default 512), chunk_overlap_tokens? (< size, default 64, or size − 1 if smaller)}` → 201 KB. Embedding profile = current default (e.g. `bge-small-en-v1.5__384__v1`), fixed for the KB's life. Name taken in this org (any case, among non-deleted KBs; race-safe) → 409 `KNOWLEDGE_BASE_NAME_TAKEN`. Overlap ≥ size → 422 `VALIDATION_ERROR`. |
| GET | `/orgs/{org_id}/knowledge-bases` | MEMBER | Paginated, newest first. Each item includes `stats`. |
| GET | `/orgs/{org_id}/knowledge-bases/{kb_id}` | MEMBER | KB + `stats: {document_count, documents_by_status{PENDING, PROCESSING, READY, FAILED}, total_bytes, chunk_count}` (documents being deleted are not counted). Unknown, deleted or another org's KB → 404 `KNOWLEDGE_BASE_NOT_FOUND`. |
| PATCH | `/orgs/{org_id}/knowledge-bases/{kb_id}` | ADMIN | Any of `{name, description, chunk_size_tokens, chunk_overlap_tokens}`; only fields sent change; `description: null` clears it; `name: null` → 422. Response = KB + `notices[]`: a chunking change says it applies to new/reprocessed documents only. Same 409/422 rules as create. |
| DELETE | `/orgs/{org_id}/knowledge-bases/{kb_id}` | ADMIN | **202** `{id, deleted_at}`. Soft delete: hidden from every read at once and its name is free again; in the same transaction every document becomes `DELETING` with a DELETE job each (enqueued after the commit). The knowledge base row is removed when its last document is gone. Already deleted → 404. |
| POST | `/orgs/{org_id}/knowledge-bases/{kb_id}/reindex` | ADMIN | Stretch: migrate KB to a new embedding profile. |

### Documents
| Method | Path | Role | Description |
|---|---|---|---|
| POST | `/orgs/{org_id}/knowledge-bases/{kb_id}/documents` | MEMBER | `multipart/form-data` with exactly one part, named `file`, carrying a filename. Accepted: PDF, DOCX, text and Markdown in UTF-8 (or UTF-16 with its byte-order mark), **detected from the content** (client type and extension ignored; `.md`/`.markdown` only selects `text/markdown`). Max size configurable (default 25 MB), enforced while streaming (ADR-023). → **202** `{document: {id, knowledge_base_id, filename, mime_type, file_size_bytes, content_hash, status: PENDING, page_count, chunk_count, error_code, error_message, uploaded_by_user_id, created_at, updated_at, processed_at}, job: {id, document_id, job_type: INGEST, status: QUEUED, stage, attempts, max_attempts, error_code, created_at}}`; document and job are created in one transaction; the job is enqueued after the commit (if the broker is unavailable the upload still succeeds and the reconciler enqueues it). Checked in this order: 404 `ORGANIZATION_NOT_FOUND` · 429 `RATE_LIMITED` (30/hour per user; fails open if Redis is down) · 404 `KNOWLEDGE_BASE_NOT_FOUND` (before the body is read) · 400 `INVALID_UPLOAD` (not multipart, missing/extra parts, malformed or truncated body) · 413 `FILE_TOO_LARGE` (`details.max_bytes`) · 415 `UNSUPPORTED_FILE_TYPE` (`details.reason`: `not_utf8_text`, `binary_content`, `not_a_word_document`, `macros`, `encrypted`, `corrupt_archive`, `archive_too_large_uncompressed`, `archive_too_many_entries`) · 422 `FILE_EMPTY` · 409 `DOCUMENT_DUPLICATE` (`details.existing_document_id`; same bytes already in this KB) · 503 `STORAGE_UNAVAILABLE`. The display filename is sanitized (last path component, NFC, no control/bidi characters, ≤ 255). The storage key is never returned. |
| GET | `/orgs/{org_id}/knowledge-bases/{kb_id}/documents` | MEMBER | Paginated, newest first → `Page[document]` (same fields as in the upload response). `status` ∈ `PENDING, PROCESSING, READY, FAILED` (else 422); `q` (≤ 200 chars) = case-insensitive substring of the filename, `%`/`_` literal, blank = no search. The cursor is bound to the filters (reused with other filters → 400 `INVALID_CURSOR`) and holds only a hash of `q`. Unknown or deleted KB → 404 `KNOWLEDGE_BASE_NOT_FOUND`. |
| GET | `/orgs/{org_id}/documents/{document_id}` | MEMBER | Document fields + `latest_job` (or null). |
| GET | `/orgs/{org_id}/documents/{document_id}/status` | MEMBER | Lightweight poll: `{document_id, status, job_status, stage, attempts, max_attempts, error_code, updated_at}` from the document and its **newest** job. `stage`: `EXTRACTING`, `CHUNKING`, `EMBEDDING`, `INDEXING` while running. `error_code` when processing failed (permanent: `PDF_INVALID`, `PDF_ENCRYPTED`, `DOCX_INVALID`, `ARCHIVE_TOO_LARGE`, `TEXT_INVALID`, `EXTRACTION_EMPTY`, `UNSUPPORTED_FILE_TYPE`, `FILE_MISSING`, `FILE_CHANGED`, `TOO_MANY_PAGES`, `TEXT_TOO_LONG`, `EXTRACTION_TIMEOUT`, `EMBEDDING_PROFILE_MISMATCH` (the knowledge base was built with another embedding model: reindex first), `EMBEDDING_FAILED`, `EMBEDDING_CONFIGURATION_INVALID`, `INDEX_FAILED`; retried first: `STORAGE_UNAVAILABLE`, `EMBEDDING_UNAVAILABLE`, `INDEX_UNAVAILABLE`, `TIME_LIMIT_EXCEEDED`, `INTERNAL_ERROR`, `LEASE_EXPIRED`). `READY` means chunked, embedded and indexed (TASK-07.05). |
| GET | `/orgs/{org_id}/documents/{document_id}/download` | MEMBER | S3: **302** to a presigned URL valid `CORTEX_STORAGE__PRESIGNED_URL_TTL_SECONDS` (default 300 s) whose response is forced to `attachment`. Local: **200** stream with the stored (detected) `Content-Type`, `Content-Disposition: attachment; filename=…; filename*=UTF-8''…`, `Content-Length`, `X-Content-Type-Options: nosniff`. Both: `Cache-Control: private, no-store`. A missing stored file fails as 500 before any byte is sent. |
| GET | `/orgs/{org_id}/documents/{document_id}/chunks` | ADMIN | Paginated chunks (debug/inspection). |
| POST | `/orgs/{org_id}/documents/{document_id}/reprocess` | MEMBER | **202** `{document, job}`: a new INGEST job `QUEUED`, the document back to `PENDING` with its error cleared, enqueued after the commit. 409 `JOB_ALREADY_ACTIVE` while a job is active (race-safe: one active job per document). Counts towards the upload limit (30/hour per user → 429). Hidden/unknown document → 404 `DOCUMENT_NOT_FOUND`. |
| DELETE | `/orgs/{org_id}/documents/{document_id}` | uploader or ADMIN | **202** `{id, status: DELETING, job}`. In one transaction the document becomes `DELETING` (invisible everywhere at once), its active job is cancelled and a DELETE job is queued; the worker removes the stored file, then the rows. Others → 403 `PERMISSION_DENIED`; already deleted → 404. The same file may be uploaded again immediately. |
| POST | `/orgs/{org_id}/search` | ADMIN | `{query (1-2000 chars), knowledge_base_ids? (1-50; default all searchable), mode: hybrid|dense|sparse (default hybrid), final_k? (1-50), top_k_dense?, top_k_sparse?, fused_k?, rerank_top_n? (1-200), rerank?, min_score?, dense_weight?, sparse_weight? (0-100)}`; omitted fields take the server's `rag.*` settings; unknown fields → 422. → 200 `{embedding_profile, knowledge_base_ids, needs_reindex, config (the effective values), hits, trace: {stages_ms (in order: scope, dense_embed, dense_search, sparse_encode, sparse_weigh, sparse_search, fuse, hydrate, rerank; absent when not run), counts (dense_hits, sparse_hits, candidates, hydrated, dropped, reranked, below_min_score, returned), total_ms}}` (trace since TASK-09.04); each hit: `{chunk_id, score, text, document_id, document_filename, knowledge_base_id, chunk_index, page_start, page_end, section_path, provenance: {dense_rank, sparse_rank, fused_score, rerank_score}}`; `score` is the last that applied (reranker, else fused, else the single retriever's); `min_score` filters on it. Checks across fields → 422 `VALIDATION_ERROR` (`final_k` > `fused_k` in hybrid, `final_k` > `rerank_top_n` when reranking, both weights 0 in hybrid); `rerank: true` where the server has `rag.rerank_enabled=false` → 422 `RERANK_DISABLED` (TASK-09.03, ADR-034). Only READY documents of live knowledge bases of the organization (re-checked in PostgreSQL). Any foreign, unknown or deleted id in `knowledge_base_ids` → 404 `KNOWLEDGE_BASE_NOT_FOUND` for the whole request; a listed knowledge base of another embedding profile → 409 `EMBEDDING_PROFILE_MISMATCH`; whitespace-only question → 422 `QUERY_EMPTY`; `EMBEDDING_UNAVAILABLE` / `INDEX_UNAVAILABLE` → 503 (retry). Rate limit: `search_per_user_per_minute` (60) → 429. The first search after an API start loads the model (~5 s). The question is never logged. Keyword scores use IDF over the knowledge bases searched only (timing `sparse_weigh`), so no other organization or knowledge base affects them (TASK-08.06). (TASK-08.05) |

All document reads show only **visible** documents: not `DELETING`, in a knowledge base that is not deleted, in the caller's organization. Anything else is 404 `DOCUMENT_NOT_FOUND`.

### Search (debug / evaluation)
| Method | Path | Role | Description |
|---|---|---|---|
| POST | `/orgs/{org_id}/search` | ADMIN | The retrieval pipeline as an endpoint (full contract in the Documents table above): ranked chunks with provenance, the effective configuration and per-stage latencies. No LLM call. |

### Conversations & chat
| Method | Path | Role | Description |
|---|---|---|---|
| POST | `/orgs/{org_id}/conversations` | MEMBER | `{knowledge_base_id, title? (1-200, trimmed)}` → 201 `conversation` (`{id, knowledge_base_id, title, created_at, updated_at}`); no title → `"New conversation"`. Unknown, deleted or foreign knowledge base → 404 `KNOWLEDGE_BASE_NOT_FOUND`; unknown fields → 422. (TASK-11.01) |
| GET | `/orgs/{org_id}/conversations` | MEMBER | The caller's own conversations, most recently active first (`updated_at`: messages and renames), keyset-paginated; `knowledge_base_id` filter (bound to the cursor, like the user). Conversations of a deleted knowledge base are not listed. |
| GET | `/orgs/{org_id}/conversations/{conversation_id}` | creator | `conversation`. Anyone else (the organization's owner and admins included) → 404 `CONVERSATION_NOT_FOUND`, identical to an unknown id. |
| PATCH | `/orgs/{org_id}/conversations/{conversation_id}` | creator | `{title}` → 200 `conversation` (bumps `updated_at`). |
| DELETE | `/orgs/{org_id}/conversations/{conversation_id}` | creator | 204, hard delete with messages and citations; usage events are kept. |
| GET | `/orgs/{org_id}/conversations/{conversation_id}/messages` | creator | History, oldest first, keyset-paginated (`limit`, `cursor`; the cursor is bound to the conversation and its creator) → `Page[message]` (the ask endpoint's message shape: citations by marker, latency and usage with `cost_usd` = the total of the message's usage events in this organization). Failed answers appear with `status: FAILED`. Anyone else → 404 `CONVERSATION_NOT_FOUND`. Three queries per page. (TASK-11.04) |
| POST | `/orgs/{org_id}/conversations/{conversation_id}/messages` | creator | Ask: `{content (1-2000, trimmed), options?: {mode?: hybrid|dense|sparse, final_k? (1-50), rerank?}}` (unknown fields → 422; `rerank: true` where the server disables it → 422 `RERANK_DISABLED`; nothing is stored when the request is refused). → 201 `{user_message, assistant_message}`; a message: `{id, role, content, status, created_at, standalone_query (user: what was searched), answer_status (ANSWERED / NOT_FOUND / WITHHELD), no_valid_citations, model, prompt_version, citations[], latency {retrieval_ms, rerank_ms, generation_ms, total_ms}, usage {prompt_tokens, completion_tokens, cost_usd (every AI call of this answer)}}`. Follow-ups are condensed from the last messages first. The first question names a conversation still called "New conversation". Model failure → the question is kept with a FAILED answer and 503 `LLM_UNAVAILABLE`; retrieval failures keep their 503 codes. Neither question nor answer is logged. (TASK-11.02) With `Accept: text/event-stream` → SSE stream (stretch, TASK-11.03). Limits (TASK-11.05): `rate_limit.ask_per_user_per_minute` (10) and `_per_hour` (120) → 429 `RATE_LIMITED` with `Retry-After`; Redis down → 503 `RATE_LIMIT_UNAVAILABLE` (fails closed: each question costs model calls); `chat.max_messages_per_conversation` (200, questions + answers, failed ones included) → 409 `CONVERSATION_FULL` (start a new conversation). Refused questions are not stored. |

Citation object:
```json
{ "marker": 1, "document_id": "…", "document_filename": "handbook.pdf",
  "page_start": 12, "page_end": 13, "section_path": "Benefits > Leave",
  "snippet": "Employees accrue 1.5 days…", "relevance_score": 0.91 }
```

### Analytics (ADMIN) — TASK-13.01, ADR-053
Owners and admins; a member → 403 `PERMISSION_DENIED`. `from` and `to` are UTC dates, both inclusive: by default the last 30 days up to today (`to` defaults to today, `from` to 29 days before `to`), at most 366 days. `from` after `to` or a longer range → 422 `INVALID_RANGE` with `details.fields` (`loc: ["query", "from" | "to"]`); a malformed date → 422 `VALIDATION_ERROR`. Every response echoes `range: {from, to}`. Percentiles are PostgreSQL `percentile_cont` (linear interpolation) rounded to whole milliseconds, with the `count` they are taken over, and null when it is 0.

| Method | Path | Description |
|---|---|---|
| GET | `/orgs/{org_id}/analytics/usage?from&to&granularity=day\|week\|month` | Usage events (they survive deletions) → `{range, granularity, totals: {events, input_tokens, output_tokens, cost_usd}, series: [{period, event_type, model, events, input_tokens, output_tokens, cost_usd}]}`. `period` is the first day of the UTC day, ISO week (Monday) or month; periods without usage are left out; ordered by period, type, model. `cost_usd` is the estimate (ADR-041), a decimal string with 6 places. |
| GET | `/orgs/{org_id}/analytics/documents?from&to` | `{range, by_status: {PENDING, PROCESSING, READY, FAILED}` (now, whatever the range; documents being deleted are left out), `uploaded` (created in the range), `processed: {documents, pages, chunks}` (became ready in the range), `processing_ms: {count, p50, p95}` (successful ingest/reindex runs finished in the range: the run itself), `end_to_end_ms` (the same runs from being requested to ready, queue and earlier attempts included), `failures: [{error_code, count}]` (runs that failed for good in the range; `UNKNOWN` without a code; most frequent first)}. |
| GET | `/orgs/{org_id}/analytics/retrieval?from&to` | Assistant messages in the range (messages of deleted conversations are gone) → `{range, latency_ms: {retrieval, rerank, generation, total: {count, p50, p95, p99}}` (completed answers only; rerank is empty while the reranker is off), `questions_per_day: [{day, questions, failed}]` (days without questions left out), `outcomes: {answered, not_found, withheld, failed}`, `not_found_rate` (not_found / (answered + not_found + withheld); null without completed answers)}. |

### Operational (non-API)
* `GET /metrics` — Prometheus exposition (TASK-09.04 and TASK-13.02; ADR-035, ADR-055). With `metrics.token` set: `Authorization: Bearer <token>` or 401 `UNAUTHENTICATED`; staging/production refuse to start without a token while `metrics.enabled`; `metrics.enabled=false` → 404. Listed in the OpenAPI schema like every route; still keep it off public routes. Metric names (labels never identify an organization, user, document or question):
  * HTTP: `cortex_http_request_seconds{method, route}` (histogram), `cortex_http_requests_total{method, route, status}`; `route` is the route template (`/api/v1/orgs/{org_id}/…`) or `unmatched`.
  * Retrieval: `cortex_retrieval_stage_seconds{stage, mode}`, `cortex_retrieval_seconds{mode, rerank}` (histograms), `cortex_retrieval_searches_total{mode, outcome}`, `cortex_retrieval_dropped_hits_total`.
  * Language model: `cortex_llm_request_seconds{model, call, outcome}` (histogram; `call` complete / stream; `outcome` ok / unavailable / request_error / cancelled / error), `cortex_llm_tokens_total{model, kind}` (prompt / completion).
  * Queue, read from the broker at each scrape: `cortex_queue_waiting_messages{queue}`, `cortex_queue_unacked_messages`, `cortex_queue_up` (0: the broker did not answer; the scrape still succeeds).
  * Process memory and CPU (`process_*`, Linux).
* Worker `GET /metrics` on `worker.metrics_port` (off unless set; compose: 9101, never published; **no token**, private network only): `cortex_task_seconds{task, outcome}` (histogram; `outcome` is the job's for job tasks: succeeded / failed / retry / skipped / lost, otherwise Celery's state: success / failure) and the worker main process's `process_*`. Prefork pool processes are summed through `PROMETHEUS_MULTIPROC_DIR` (ADR-055).
* `GET /api/v1/docs`, `/api/v1/openapi.json` — in development, test and staging; 404 in production (ADR-062).
* Any request: a `Host` not in `trusted_hosts` → 400 `INVALID_HOST` (not for health checks and `/metrics`); a body over `max_request_body_bytes` (256 KiB; uploads have their own limit) → 413 `PAYLOAD_TOO_LARGE`. Every answer carries security headers and, unless the route sets another, `Cache-Control: no-store`. CORS: only `cors_origins`, with credentials.

## 4. Rate limits (initial values, configurable)

| Scope | Limit |
|---|---|
| `POST /auth/login` | 10 / min per IP, 5 / min per email |
| `POST /auth/register` | 5 / hour per IP |
| Upload (`POST …/documents`) | 30 / hour per user (fails open) |
| Ask question | 20 / min per user |
| Everything else authenticated | 300 / min per user |
| `POST /orgs/{org_id}/conversations/{id}/messages` | 10 / min and 120 / h per user (fails closed) |

Implemented with a Redis sliding-window log, checked and recorded atomically in one Lua script (ADR-011). Rejected requests are not counted, so retrying while blocked does not extend the block; `Retry-After` is the time until the oldest counted request leaves the window. If Redis is unavailable the limiter **fails closed for auth endpoints** (503 `RATE_LIMIT_UNAVAILABLE`) and fails open (logged) for policies that opt in. Live: login and register (TASK-03.07, fail closed) and upload (TASK-04.05, fails open: a soft quota, so uploads keep working during a Redis outage). The others arrive with their endpoints.
