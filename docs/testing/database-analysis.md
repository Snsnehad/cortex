# Database query analysis

The SQL behind the API's common requests, what it costs and how PostgreSQL runs it (TASK-14.06). Measured 2026-12-16. API-level latency under load is in [performance.md](performance.md).

## Summary

* **No sequential scan without an index to replace it.** Every read the API sent (42 distinct reads, 52 statements in all) was also planned with sequential scans discouraged; each one then used an index. The scans that remain in the normal plans are of small tables, where PostgreSQL rightly reads the whole table.
* **One missing index, added**: the documents report scanned every organization's processing jobs. With `ix_processing_jobs_organization_id_finished_at` (migration `c4e8a1f2b6d3`) both of its job queries use the index: 0.55 ms → 0.14 ms and 0.31 ms → 0.14 ms at this size. The gain grows with the number of jobs.
* **One cost that grows with knowledge-base size, left as it is (decision P-7, 2026-12-16: revisit when a knowledge base passes ~10,000 chunks).** Every search and question counts how many chunks of the searched knowledge bases contain each query word (BM25 statistics computed per organization, ADR-033). That reads every chunk of those knowledge bases: 7 ms for this corpus, **73 ms at 10× and 213 ms at 30×**, roughly 8 ms per 1,000 chunks. At 30× (about 13,500 pages) a hybrid search, about 90–110 ms today, would take roughly three times as long. The fix is a stored per-knowledge-base term count kept up to date by ingestion (as `term_stats.py` already notes); that is a schema and ingestion change, so it was proposed and, for now, declined.
* Everything else is fast: apart from those statistics, no read took over 1 ms in PostgreSQL.

## Before and after

| Query (request) | Before | After |
|---|---|---|
| Processing times percentiles (documents report) | 0.55 ms, sequential scan of all 1,450 jobs for 10 rows | 0.14 ms, `ix_processing_jobs_organization_id_finished_at` |
| Failures by error code (documents report) | 0.31 ms, `ix_processing_jobs_status_lease_expires_at` then filter | 0.14 ms, `ix_processing_jobs_organization_id_finished_at` |

Times from `EXPLAIN ANALYZE` with the parameters the API sent, in the same data before (`db-20261216T073238Z.json`) and after (`db-20261216T075921Z.json`) the migration.

## Keyword statistics by knowledge-base size

The recorded statistics query with the most query words (10) on the corpus knowledge base, then with its chunks copied 10 and 30 times (in a transaction that is rolled back):

| Chunks searched | Time | Plan |
|---|---|---|
| 909 (the corpus, 451 PDF pages + 4 files) | 7.2 ms | nested loop over the chunks |
| 9,090 | 73.4 ms | bitmap index on documents, hash join, sequential read of the chunks |
| 27,270 | 213.2 ms | same |

The time is linear in the chunks of the searched knowledge bases, whatever other organizations hold (the `(organization_id, knowledge_base_id)` index keeps their chunks out). Options, cheapest first:

1. Keep it, and revisit when a knowledge base passes ~10,000 chunks (~5,000 pages): +70 ms per search.
2. Store per knowledge base and profile the chunk count and, per term, the number of chunks containing it; ingestion and deletion update them in the same transaction as the chunks. A search then reads a few rows. Needs a table, a migration, changes in the ingestion and deletion paths, and a consistency test against today's query.

## Hot statements

PostgreSQL's own totals (`pg_stat_statements`, this database only, 6 rounds of every request including the warm-up):

| Statement | Calls | Mean | Request |
|---|---|---|---|
| Answer outcomes count (`messages` ⋈ `conversations`) | 12 | 4.2 ms | retrieval report |
| Hydrate the hits (`document_chunks` by id) | 18 | 2.5 ms | search, ask |
| Retrieval latency percentiles | 12 | 3.7 ms | retrieval report |
| Questions per day | 12 | 3.6 ms | retrieval report |
| Keyword statistics (one statement per number of query words: 5, 6, 7, 8, 10) | 2–6 each | 4.3–8.8 ms | search, ask |

The retrieval report's three queries read the first seeded organization's 90 days of history (about 175 conversations and 830 messages) through `ix_conversations_org_user_updated_at` and `ix_messages_conversation_id_created_at`.

**Paginated lists** (documents, its next page, conversations, messages) each take about 0.2 ms through an index (`ix_documents_organization_id_status` with the knowledge base's unique index, `ix_conversations_org_user_updated_at`, `ix_messages_conversation_id_created_at`), then sort the few rows they find. Indexes in page order exist (`ix_documents_knowledge_base_id_created_at` and the two above), but with 10 documents per knowledge base the planner prefers to sort; long lists were not measured. The TASK-02.07 note (ties on `created_at`) did not show: no large groups of equal timestamps in this data.

## Method

`uv run python -m scripts.db_analysis` (from `backend/`), in a throwaway database removed afterwards:

1. **Data**: the evaluation corpus indexed for one organization, plus 40 organizations with the demo seed's 90 days of history: 42,932 usage events, 33,124 messages, 20,177 citations, 7,056 conversations, 1,450 documents and jobs, 121 knowledge bases. Only the corpus has chunks (909). The analysis account is also an admin of the first seeded organization, so its reports read full-size data.
2. **Requests**: the API in process (ASGI, fake language model, rate limits raised) receives every common request 5 times after a warm-up: login, the account, organizations, knowledge bases, a document list and its next page, a document, search, a conversation with two questions, conversation and message lists, and the three analytics reports (for both organizations). A SQLAlchemy listener on the API's engine records each statement, the requests that sent it, its time and one set of parameters.
3. **Plans**: every recorded statement is explained with its parameters in a transaction that is rolled back: reads with `EXPLAIN (ANALYZE, BUFFERS)`, writes planned only. A sequential scan of a table over 1,000 rows is flagged. Each read is planned again with `enable_seqscan = off`: a sequential scan that remains means no index can serve it.
4. **Statistics**: `ANALYZE` before the requests (as autovacuum would have), `pg_stat_statements` reset for this database only.

Results: `eval/runs/db-<time>.json` (ignored by git). A full run takes about 12 minutes here, most of it indexing the corpus.

## Limits

* One small installation's worth of data on a laptop (hardware as in [performance.md](performance.md)). The plans are what matters; the milliseconds are this machine's.
* Only the corpus organization has chunks, so the chunk queries were not tested against other organizations' chunks. The index that separates them (`organization_id, knowledge_base_id`) exists and the scan check found every read can use an index.
* Uploads, ingestion and the worker's queries (job claiming, the reconciler) were not part of the requests. They have their own indexes (in the job model) but were not measured here.
