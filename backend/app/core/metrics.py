"""Prometheus metrics (TASK-09.04, TASK-13.02, ADR-055): the API's definitions and the
exposition for GET /metrics. The queue-depth gauges live with the endpoint
(`app/api/metrics.py`), the worker's task metrics in `app/workers/metrics.py`.

The API runs as one process (one uvicorn worker), so the default in-process registry is
exact; it also carries the process collector (resident memory, CPU), which matters for an
API sized to 512 MiB.

Labels are low-cardinality and never identify a tenant or a question: stage names and
modes are fixed sets. Organization or knowledge-base ids, queries and user ids must never
become labels (an unbounded number of series, and the endpoint would leak them).
"""

from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, Counter, Histogram, generate_latest

# Retrieval stages run from ~1 ms (fusion) to seconds (first model load, reranking).
LATENCY_BUCKETS = (
    0.001,
    0.0025,
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)

RETRIEVAL_STAGE_SECONDS = Histogram(
    "cortex_retrieval_stage_seconds",
    "Time spent in one retrieval stage.",
    ["stage", "mode"],
    buckets=LATENCY_BUCKETS,
)
RETRIEVAL_SECONDS = Histogram(
    "cortex_retrieval_seconds",
    "Time for a whole retrieval, scope resolution included.",
    ["mode", "rerank"],
    buckets=LATENCY_BUCKETS,
)
RETRIEVAL_SEARCHES = Counter(
    "cortex_retrieval_searches",
    "Retrievals by outcome: hits, no_hits or error.",
    ["mode", "outcome"],
)
RETRIEVAL_DROPPED_HITS = Counter(
    "cortex_retrieval_dropped_hits",
    "Index hits PostgreSQL refused at hydration (document not READY, gone or outside the "
    "scope). Steadily rising: the index and the database disagree (see the reconciler).",
)


# --- HTTP (TASK-13.02) ------------------------------------------------------------------------

# Most requests take milliseconds; asking a question waits for the model (tens of seconds).
HTTP_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)
# Requests that matched no route (scanners, typos) share one label value instead of one series
# per path.
UNMATCHED_ROUTE = "unmatched"

HTTP_REQUEST_SECONDS = Histogram(
    "cortex_http_request_seconds",
    "Time to answer an HTTP request, by route template (never the path with its ids).",
    ["method", "route"],
    buckets=HTTP_BUCKETS,
)
HTTP_REQUESTS = Counter(
    "cortex_http_requests",
    "HTTP requests answered, by route template and status code.",
    ["method", "route", "status"],
)

# --- language model calls (TASK-13.02) ---------------------------------------------------------

LLM_BUCKETS = (0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 20.0, 30.0, 60.0, 120.0)

LLM_REQUEST_SECONDS = Histogram(
    "cortex_llm_request_seconds",
    "Time for one language model call (answers and follow-up rewrites), retries included. "
    "outcome: ok, unavailable (temporary), request_error (permanent), cancelled or error.",
    ["model", "call", "outcome"],
    buckets=LLM_BUCKETS,
)
LLM_TOKENS = Counter(
    "cortex_llm_tokens",
    "Tokens the language model service reported: kind=prompt (sent) or completion (written).",
    ["model", "kind"],
)


def exposition() -> tuple[bytes, str]:
    """The current metrics in Prometheus' text format, and its content type."""
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
