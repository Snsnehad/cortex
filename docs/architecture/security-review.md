# Security review: OWASP API Security Top 10 (2023)

TASK-15.01, 2026-12-23. The API code (40 routes and `/metrics`) read against each of the ten risks; suspected weaknesses were first reproduced against the running application, then fixed with a regression test or recorded below. How the controls work: [security-model.md](security-model.md).

This is a review by the project's own developer (an AI assistant), not an independent penetration test. File parsing and prompt injection have their own review (TASK-15.04).

## Result

No way to read or change another organization's data was found. **Six weaknesses fixed**, all missing limits or missing input checks; **one left as it is by your decision** (P-8, session lifetime); the rest is planned work or accepted, in [Open points](#open-points).

| Risk | Verdict |
|---|---|
| API1 Broken object level authorization | Holds |
| API2 Broken authentication | Fixed F-1; accepted for now: P-8 |
| API3 Broken object property level authorization | Holds |
| API4 Unrestricted resource consumption | Fixed F-2, F-3; open: O-1 to O-4 |
| API5 Broken function level authorization | Holds |
| API6 Unrestricted access to sensitive business flows | Fixed F-4 |
| API7 Server side request forgery | Holds: no user-supplied address is ever fetched |
| API8 Security misconfiguration | Fixed F-5; the rest fixed in TASK-15.03 |
| API9 Improper inventory management | Holds; no API docs in production since TASK-15.03 |
| API10 Unsafe consumption of APIs | Fixed F-5, F-6 |

## Fixed

| # | Weakness, as reproduced | Fix |
|---|---|---|
| F-1 | `POST /auth/me/password` had no attempt limit: 12 wrong guesses in a row were all checked. Someone with a stolen access token (15 minutes) could guess the password and take the account over for good; each guess also costs an Argon2 hash. | 10 attempts per user and hour, checked before the hash; fails closed |
| F-2 | `POST …/documents/{id}/reprocess` had no limit: any member could start ingestion (CPU, or paid embeddings) again and again, past the 30 uploads per hour. | Counts towards the same quota as uploads |
| F-3 | `POST /orgs` had no limit: one user created 40 organizations in a row. | 10 per user and hour; fails closed |
| F-4 | `POST /orgs/{id}/members` answers whether an email has an account, and on success returns the person's **full name**. The security model called this an admin-only gap (G-4), but anyone can create an organization and be its owner: a new user tested 60 addresses unhindered. | 30 per **user** and hour, across all their organizations; fails closed. The answer itself remains (O-5) |
| F-5 | A NUL character (`\u0000`) in a text field passed validation and failed in the database: 11 requests answered 500, among them login (no account needed), names, titles, questions and the document search. No data was exposed, but errors on demand hide real ones and fill the log with tracebacks. A NUL, or a model name over 120 characters, in the **language model's reply** would have lost the answer in the same way. | Every request body is a `RequestModel`, which answers 422 and names the field; a test fails if a route takes a body that is not one. The model client removes NUL and cuts the name |
| F-6 | Staging and production accepted an `http://` address for the language model or embedding service together with an API key: key and customers' text would travel readable. | Refused at startup. Without a key it stays allowed (a model server on the private network) |

Tests: `test_abuse_limits_api.py`, `test_request_models.py`, and cases in `test_settings.py` and `test_llm_openai_compatible.py`.

## The ten risks

**API1, object level authorization.** Every `/orgs/{org_id}/…` route depends on `OrgContextDep`, which looks the membership up by organization and user on each request. Services look children up by `(organization_id, id)`, conversations also by their creator. Foreign and unknown ids give the same 404. Composite foreign keys refuse cross-tenant rows. Vector search always carries the organization and its knowledge bases (`SearchScope`), and hits are read again from PostgreSQL within that scope. `test_tenant_isolation.py` probes every organization route as another organization's owner, admin and member, and fails for a route without a case.

**API2, authentication.** HS256 is fixed at verification, all claims are required, and the key is derived from the secret. Users are loaded on every request, so a deactivated account stops at once. Login gives one answer and one timing for unknown, wrong and deactivated. Refresh tokens are random, stored hashed and rotated, and reuse ends the session. The password change was the one unprotected place to guess a password (F-1). Sessions have no absolute end: P-8.

**API3, object properties.** Every response is built from an explicit schema; no database row is returned as it is. `password_hash`, storage keys and token hashes are in none of them. Request bodies name the fields they accept, and services take them one by one, so `role`, `is_active` or `organization_id` cannot be slipped in: unknown fields are refused in the chat and search bodies and ignored in the others. Validation errors never repeat the submitted value.

**API4, resource consumption.** Limited: login, registration, uploads (25 MB, enforced while streaming), search, questions (minute and hour, failing closed because they cost money), page size, question length, messages per conversation, PDF pages, extracted text and extraction time. Reprocessing and organizations were not (F-2, F-3). No database connection is held while waiting for the language model: every step commits before the call.

**API5, function level authorization.** Roles come from the database per request through `AdminContext` / `OwnerContext`. Membership changes read them again under a lock. There are no hidden administrative routes: every route is in the OpenAPI document, which the isolation test reads.

**API6, sensitive business flows.** The flows worth automating are sign-up (5 per hour and IP), asking (costs money, limited per user) and looking accounts up (F-4).

**API7, server side request forgery.** No request field is a URL, and none becomes part of a host name. Outgoing calls go only to addresses from the server's settings, and redirects are not followed. Documents are uploaded, never fetched from a link. Images in answers are removed, so a poisoned document cannot make the reader's browser call out.

**API8, configuration.** Staging and production refuse to start with development secrets, debug, wildcard or http CORS origins, local storage, a cookie without `Secure`, rate limits off, the fake model, unprotected metrics, and now a key sent over http (F-6). Errors are generic, readiness shows only exception class names. Missing: security headers, trusted hosts, a general body-size limit (TASK-15.03).

**API9, inventory.** One version (`/api/v1`) plus `/metrics`. CI fails when the committed OpenAPI document differs from the code. `/api/v1/docs` was public in every environment; since TASK-15.03 it is off in production.

**API10, unsafe consumption of APIs.** The model's output is treated as untrusted: citations are checked against the sources given, images removed, repeated instructions withheld. Calls have timeouts and bounded retries, malformed replies become a clean 503. Characters the database cannot store were not handled (F-5).

## Open points

| # | Point | Risk | Plan |
|---|---|---|---|
| **P-8** | **A session never ends while it is used**: each refresh gives a new 14-day token (G-2). A thief who keeps refreshing stays in until the user also refreshes (which ends both), logs out or changes the password elsewhere | Medium | **Left as it is for now (your decision, 2026-12-23).** Ask again before the public deployment (Phase 16). The option: end every session 90 days after login. It needs no new column |
| O-1 | No spending limit per organization or in total. One user is limited to 120 questions an hour, but accounts are free (5 per hour and IP) | Medium in public | Set a hard monthly limit at the model provider before deployment (Phase 16); a limit per organization is a product decision |
| O-2 | No storage limit per organization: 30 files of 25 MB per user and hour | Low now | With the cost estimate in Phase 16 |
| O-3 | No general limit per user on cheap requests (lists, new conversations, knowledge bases), nor on `/auth/refresh` and `/auth/logout`. IP limits count the load balancer's address behind one (G-3) | Low | Limit at the proxy, with the trusted-proxy setting (Phase 16) |
| O-4 | Where reranking is switched on (off by default), a search may ask for up to 200 reranked chunks: over a minute of CPU, judging by about 10 s for 30 | Low while off | Lower the maximum before switching reranking on |
| O-5 | Adding a member still tells whether an email has an account, and joins the person without asking them. Registration tells it too (5 per hour and IP) | Low, limited now | Needs invitations by email, which are out of scope (G-9) |
| O-6 | Five wrong logins a minute lock an account's login for that minute, so an attacker can keep someone out who is not signed in | Low | Accepted: the alternative is unlimited guessing. Existing sessions keep working |
| O-7 | Used and expired refresh tokens are never deleted | Housekeeping | A cleanup job before the public deployment; if P-8 is taken up, it must keep the login time of live sessions |
