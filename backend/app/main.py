"""Application factory.

Run locally from ``backend/``::

    uv run uvicorn app.main:create_app --factory --reload --port 8000

A factory (instead of a module-level ``app``) means importing this module has no side effects:
settings are loaded when the app is built, and tests build isolated apps with their own
Settings.
"""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import redis.asyncio as redis
from anyio import to_thread
from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from app.api.errors import register_exception_handlers
from app.api.metrics import METRICS_PATH
from app.api.metrics import router as metrics_router
from app.api.v1.router import api_router
from app.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.core.pagination import CursorCodec
from app.core.passwords import PasswordHasher
from app.core.rate_limit import RateLimiter
from app.core.tokens import AccessTokenService
from app.database.session import create_engine, create_session_factory
from app.dependencies.rate_limit import RateLimitGuard
from app.middleware.request_context import REQUEST_ID_HEADER, RequestContextMiddleware
from app.middleware.request_guards import RequestBodyLimitMiddleware, TrustedHostMiddleware
from app.middleware.security_headers import SecurityHeadersMiddleware
from app.rag.embeddings import create_embedding_provider
from app.rag.embeddings.profiles import ProfileRegistry
from app.rag.embeddings.sparse import create_sparse_encoder
from app.rag.index.vector_index import VectorIndex
from app.rag.llm import create_llm
from app.rag.llm.metered import MeteredLLM
from app.rag.retrieval.rerank import create_reranker
from app.storage import create_storage
from app.workers.queue import CeleryJobQueue, create_producer

API_V1_PREFIX = "/api/v1"
APP_VERSION = "0.1.0"
DOCS_PATH = f"{API_V1_PREFIX}/docs"
UPLOAD_PATH = re.compile(f"{API_V1_PREFIX}/orgs/[^/]+/knowledge-bases/[^/]+/documents")
HEALTH_PATHS = (f"{API_V1_PREFIX}/health/live", f"{API_V1_PREFIX}/health/ready")

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    # Close every pooled connection on shutdown so the database sees a clean disconnect
    # instead of connections dropped mid-session.
    await app.state.db_engine.dispose()
    await app.state.redis.aclose()
    await app.state.broker.aclose()
    await app.state.storage.aclose()
    await app.state.embedder.aclose()
    await app.state.sparse_encoder.aclose()
    await app.state.reranker.aclose()
    await app.state.vector_index.aclose()
    await app.state.llm.aclose()
    await to_thread.run_sync(app.state.job_queue.close)
    logger.info("app.shutdown", db_pool="disposed", redis="closed", storage="closed")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)
    docs_enabled = settings.environment.serves_api_docs

    app = FastAPI(
        lifespan=lifespan,
        title="Cortex API",
        version=APP_VERSION,
        summary="Multi-tenant AI knowledge & research engine",
        debug=settings.debug,
        openapi_url=f"{API_V1_PREFIX}/openapi.json" if docs_enabled else None,
        docs_url=DOCS_PATH if docs_enabled else None,
        redoc_url=None,
    )
    app.state.settings = settings
    # Creating the engine opens no connection; the pool fills on first use.
    app.state.db_engine = create_engine(settings)
    app.state.session_factory = create_session_factory(app.state.db_engine)
    # Signs pagination cursors; key derived from the JWT secret (never used directly).
    app.state.cursor_codec = CursorCodec(settings.auth.jwt_secret.get_secret_value().encode())
    # One hasher per process (it caches the dummy hash used for unknown-email logins).
    app.state.password_hasher = PasswordHasher()
    # Issues and verifies access tokens; its own derived key.
    app.state.access_tokens = AccessTokenService(
        settings.auth.jwt_secret.get_secret_value(),
        ttl_seconds=settings.auth.access_token_ttl_seconds,
    )
    # Shared Redis client (connects lazily). Short timeouts: a rate-limit check must fail
    # fast when Redis is down instead of holding the request.
    rl_timeout = settings.rate_limit.redis_timeout_seconds
    app.state.redis = redis.Redis.from_url(
        settings.redis.url.get_secret_value(),
        socket_timeout=rl_timeout,
        socket_connect_timeout=rl_timeout,
    )
    app.state.rate_limits = RateLimitGuard(
        RateLimiter(app.state.redis, key_prefix=settings.rate_limit.key_prefix), settings
    )
    # The Celery broker, read only to report the queue's depth on /metrics (TASK-13.02);
    # bounded like enqueueing, so a broker that is down cannot hold a scrape.
    broker_timeout = settings.worker.enqueue_timeout_seconds
    app.state.broker = redis.Redis.from_url(
        settings.worker.broker_url.get_secret_value(),
        socket_timeout=broker_timeout,
        socket_connect_timeout=broker_timeout,
    )
    # File storage (local or S3). Building it touches neither disk nor network.
    app.state.storage = create_storage(settings.storage)
    # Enqueues background jobs (a producer only; connects on first use).
    app.state.job_queue = CeleryJobQueue(create_producer(settings))
    # Search (TASK-08.02): the query embedding model loads on the first search (~6 s,
    # ~240 MiB), not here; the vector index connects on first use.
    app.state.embedder = create_embedding_provider(settings.embeddings)
    app.state.sparse_encoder = create_sparse_encoder(settings.embeddings)  # BM25, lazy
    app.state.reranker = create_reranker(settings)  # loaded only if a search reranks
    app.state.vector_index = VectorIndex.create(settings)
    app.state.profiles = ProfileRegistry(settings)
    # Answers (TASK-10.01): an HTTP client that connects on the first question.
    # Timed and its tokens counted for /metrics (TASK-13.02).
    app.state.llm = MeteredLLM(create_llm(settings.llm))
    app.include_router(api_router, prefix=API_V1_PREFIX)
    if settings.metrics.enabled:  # Prometheus (TASK-09.04); a token in staging/production
        app.include_router(metrics_router)
    register_exception_handlers(app)
    add_middleware(app, settings)

    logger.info(
        "app.created",
        environment=settings.environment.value,
        version=APP_VERSION,
        log_format=settings.log_format,
    )
    return app


def add_middleware(app: FastAPI, settings: Settings) -> None:
    """Innermost first: each one added wraps those before it. A request passes security
    headers → CORS → request context (id, log, 500) → host check → body limit → route."""
    app.add_middleware(
        RequestBodyLimitMiddleware,
        max_bytes=settings.max_request_body_bytes,
        upload_path=UPLOAD_PATH,
    )
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=settings.trusted_hosts,
        exempt_paths=(*HEALTH_PATHS, METRICS_PATH),
    )
    # Health probes and metrics scrapes every few seconds would drown the access log.
    app.add_middleware(
        RequestContextMiddleware,
        quiet_paths=(*HEALTH_PATHS, METRICS_PATH),
        route_prefixes=(API_V1_PREFIX,),
    )
    # Outside the request context, so that a page may read our error answers too. The web app
    # shares the API's origin and needs none of this; an empty list allows no other origin.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,  # the refresh cookie; still SameSite=Strict
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Requested-With", REQUEST_ID_HEADER],
        expose_headers=["Retry-After", REQUEST_ID_HEADER],
    )
    app.add_middleware(
        SecurityHeadersMiddleware,
        hsts=settings.environment.is_deployed,
        docs_path=DOCS_PATH if settings.environment.serves_api_docs else None,
    )
