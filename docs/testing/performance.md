# API performance under load

Latency and throughput of the API's main requests with 1, 4 and 8 simultaneous users (TASK-14.05). Measured 2026-12-16 on a laptop. In-process retrieval timings per mode are in [retrieval-evaluation.md](retrieval-evaluation.md); ingestion speed in [ingestion-benchmark.md](ingestion-benchmark.md).

## Results

Each simulated user sends its next request as soon as the last one is answered, for 30 s after a 3 s warm-up, with its own account. Latency is measured by the client, from sending the request to reading the whole response.

| Scenario | Users | Requests | Errors | Req/s | p50 | p95 | p99 |
|---|---|---|---|---|---|---|---|
| Login | 1 | 393 | 0 | 13.1 | 71 ms | 94 ms | 105 ms |
| Login | 4 | 969 | 0 | 32.2 | 122 ms | 144 ms | 156 ms |
| Login | 8 | 1,050 | 0 | 34.9 | 230 ms | 269 ms | 301 ms |
| List documents | 1 | 1,059 | 0 | 35.3 | 29 ms | 34 ms | 47 ms |
| List documents | 4 | 2,772 | 0 | 92.3 | 42 ms | 51 ms | 62 ms |
| List documents | 8 | 2,495 | 0 | 83.0 | 82 ms | 168 ms | 290 ms |
| Search (hybrid) | 1 | 277 | 0 | 9.2 | 107 ms | 132 ms | 148 ms |
| Search (hybrid) | 4 | 668 | 0 | 22.2 | 176 ms | 210 ms | 267 ms |
| Search (hybrid) | 8 | 686 | 0 | 22.7 | 348 ms | 415 ms | 457 ms |
| Ask (fake model) | 1 | 159 | 0 | 5.3 | 192 ms | 219 ms | 254 ms |
| Ask (fake model) | 4 | 428 | 0 | 14.2 | 274 ms | 340 ms | 374 ms |
| Ask (fake model) | 8 | 436 | 0 | 14.4 | 545 ms | 648 ms | 760 ms |

No request failed (11,392 in all).

## What the numbers say

* **One API process tops out at about 4 users for the CPU-heavy requests**: search at ~22 and asking at ~14 requests per second. From 4 to 8 users throughput stays flat and latency doubles: requests queue, nothing fails. Reading a list goes further (92 per second) and drops a little at 8 users, when the client, the API, PostgreSQL, Qdrant and Redis all compete for this laptop's 6 cores.
* **Search over HTTP costs about 15 ms more than in process**: 107 ms median against 91 ms for the same hybrid search inside the retrieval evaluation. That is authentication, the rate-limit check, the scope query and JSON.
* **Asking costs about 85 ms more than searching**, with an instant fake model: storing the question and the answer with its citations, usage and cost, and from the second question on, loading the conversation's history. With a real model the model's own time (typically seconds) will dominate.
* **Login is deliberately slow** (Argon2 password hashing, ~70 ms) and runs in a thread, so it scales to ~35 logins per second. Logins are also rate limited per address and per account in normal use.
* **More capacity**: the Docker image runs one uvicorn worker; more API processes (replicas or `--workers`) behind the load balancer add capacity roughly per CPU core, as each loads its own embedding models: a worker process with the same models peaks at about 460 MiB (ingestion benchmark); the API process itself was not measured here. Whether inference blocks the event loop (risk R9) cannot be told apart from plain CPU saturation in this test; TASK-14.06 looks at the database side.

## Not measured

* **A real language model** (B-03: no endpoint or key yet). With one, asking is limited by the model's latency and the provider's rate limits, not by Cortex. The test then needs `CORTEX_LLM__*` set and the fake-model line removed from `server_environment`; it would cost money for every question.
* **Uploads and ingestion under load** (ingestion runs in the worker; see the ingestion benchmark), streaming answers, and more than 8 users.
* **Rate limits**: raised out of the way here. With the defaults a single user is stopped at 60 searches and 10 questions per minute.

## Setup

* **Corpus**: the 10 evaluation documents ([eval/README.md](../../eval/README.md)), indexed in 584 s before the test. Searches and questions are the 50 evaluation questions in turn.
* **Server**: the real API (`uvicorn app.main:create_app --factory`, one worker, as in the Docker image) as a separate process on the host, with the server's default retrieval settings (hybrid, 6 results, no reranking), the fake language model and rate limits raised to 1,000,000 per window. Accounts are organization admins (search is an admin endpoint).
* **Client**: one Python process (httpx, asyncio), one connection per user, on the same machine.
* **Hardware**: AMD Ryzen 5 5500U laptop (6 cores / 12 threads, 2.1 GHz), 5.9 GB RAM, Windows 10 Pro 22H2, Python 3.12; PostgreSQL, Qdrant and Redis in Docker Desktop 29.9 (WSL2) on the same machine.

The plan named Locust; this test uses a small runner on httpx, already a dependency, to avoid installing Locust and its dependencies on a machine short of memory and disk. It measures the same things (latency percentiles and throughput per request type).

## Running it

From `backend/`, with the Compose services up and the corpus built:

```powershell
uv run python -m scripts.load_test
uv run python -m scripts.load_test --users 1 4 --seconds 10 --scenarios search ask --documents 2
```

It creates a database `cortex_eval_…`, Qdrant collections `eval_…`, rate-limit keys `cortex:load:…` and a temporary folder, and removes all of them at the end; the developer's own data is not touched. The test accounts get random passwords that exist only in memory. A full run takes about 18 minutes here (10 of them indexing). Results go to `eval/runs/load-<time>.json` (ignored by git); this report's run is `load-20261216T065505Z.json`.

One run, on a laptop doing nothing else: treat the figures as this machine's, and differences under ~10% between runs as noise.
