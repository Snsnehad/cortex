"""Typed application settings.

Every value comes from environment variables prefixed ``CORTEX_``. Nested groups use a
double underscore, e.g. ``CORTEX_DATABASE__PASSWORD``. In local development a ``.env``
file at the repository root is read as well; real environment variables always win.

Safety rules for ``staging`` and ``production`` live in one place
(:meth:`Settings._enforce_deployed_environment_rules`) so a misconfigured deployment fails
at startup instead of running with development defaults.
"""

import os
import re
from collections.abc import Iterator
from decimal import Decimal
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import quote

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = REPO_ROOT / ".env"
ENV_PREFIX = "CORTEX_"
ENV_NESTED_DELIMITER = "__"

# Development-only defaults. Staging/production refuse to start while these are in use.
DEV_JWT_SECRET = "dev-only-insecure-jwt-secret-change-me-0123456789"  # noqa: S105
DEV_DATABASE_PASSWORD = "cortex"  # noqa: S105
MIN_JWT_SECRET_LENGTH = 32
# What browsers send as Origin: no path, no trailing slash, lower case.
_ORIGIN = re.compile(r"https?://[a-z0-9.-]+(:\d+)?")
_HOST_NAME = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?")


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"

    @property
    def is_deployed(self) -> bool:
        """True for environments reachable by real users (strict safety rules apply)."""
        return self in {Environment.STAGING, Environment.PRODUCTION}

    @property
    def serves_api_docs(self) -> bool:
        """Swagger UI and the OpenAPI document. Not in production: the page runs a script from
        a CDN on the origin that holds the users' refresh cookies."""
        return self is not Environment.PRODUCTION


class DatabaseSettings(BaseModel):
    # 127.0.0.1, not "localhost": on Windows async clients try IPv6 ::1 first and lose ~2 s
    # per connection before falling back to IPv4 (compose binds IPv4 only).
    host: str = "127.0.0.1"
    port: int = Field(default=15432, ge=1, le=65535)  # Cortex compose host port
    user: str = "cortex"
    password: SecretStr = SecretStr(DEV_DATABASE_PASSWORD)
    name: str = "cortex"
    pool_size: int = Field(default=10, ge=1, le=100)
    max_overflow: int = Field(default=10, ge=0, le=100)
    echo_sql: bool = False

    @property
    def url(self) -> str:
        """SQLAlchemy URL for psycopg 3 (works for both the async and sync engines)."""
        user = quote(self.user, safe="")
        password = quote(self.password.get_secret_value(), safe="")
        return f"postgresql+psycopg://{user}:{password}@{self.host}:{self.port}/{self.name}"


class RedisSettings(BaseModel):
    url: SecretStr = SecretStr("redis://127.0.0.1:16379/0")  # Cortex compose host port


class QdrantSettings(BaseModel):
    url: str = "http://127.0.0.1:16333"  # Cortex compose host port
    api_key: SecretStr | None = None
    collection_prefix: str = Field(default="cortex_", pattern=r"^[a-z][a-z0-9_]*$")
    timeout_seconds: float = Field(default=10.0, gt=0)


class StorageSettings(BaseModel):
    backend: Literal["local", "s3"] = "local"
    local_root: Path = REPO_ROOT / ".data" / "storage"
    s3_bucket: str | None = None
    s3_region: str | None = None
    # Only for S3-compatible services in testing (e.g. MinIO); empty for real AWS.
    s3_endpoint_url: str | None = None
    # Server-side encryption for every object: S3-managed keys, or KMS (optionally a specific
    # key; without one, the account's AWS-managed key for S3 is used).
    s3_sse: Literal["AES256", "aws:kms"] = "AES256"
    s3_kms_key_id: str | None = None
    # Lifetime of direct download links (S3 presigned GET).
    presigned_url_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    max_upload_bytes: int = Field(default=25 * 1024 * 1024, gt=0)

    @model_validator(mode="after")
    def _s3_requires_bucket(self) -> Self:
        if self.backend == "s3" and not self.s3_bucket:
            raise ValueError("storage.s3_bucket is required when storage.backend is 's3'")
        if self.s3_kms_key_id and self.s3_sse != "aws:kms":
            raise ValueError("storage.s3_kms_key_id requires storage.s3_sse = 'aws:kms'")
        return self


class AuthSettings(BaseModel):
    jwt_secret: SecretStr = SecretStr(DEV_JWT_SECRET)
    jwt_algorithm: Literal["HS256"] = "HS256"
    access_token_ttl_seconds: int = Field(default=15 * 60, ge=60, le=60 * 60)
    refresh_token_ttl_days: int = Field(default=14, ge=1, le=90)
    # Browsers drop Secure cookies on plain http://localhost, so this is off in development.
    refresh_cookie_secure: bool = False


PROFILE_NAME_MAX = 120  # knowledge_bases / document_chunks .embedding_profile


class EmbeddingSettings(BaseModel):
    provider: Literal["fastembed", "openai_compatible"] = "fastembed"
    model: str = "BAAI/bge-small-en-v1.5"
    dimensions: int = Field(default=384, gt=0)
    # 2: keyword IDF per search scope, collection without Qdrant's idf modifier (TASK-08.06).
    profile_version: int = Field(default=2, ge=1)
    batch_size: int = Field(default=32, ge=1, le=2048)
    # The model's input limit in tokens (bge-small: 512). Chunks stay below it, leaving
    # room for the model's own special tokens (TASK-06.05).
    max_input_tokens: int = Field(default=512, ge=16)
    # fastembed (local ONNX model, TASK-07.01). The model files are downloaded once into
    # cache_dir (keep it on a real disk: in containers /tmp is memory). threads: ONNX
    # threads per worker process. The ONNX memory arena is off by default: measured on
    # bge-small, it raised peak memory from ~205 MiB to 310-760 MiB (batch 4-32) for
    # 15-20 % more speed.
    cache_dir: str = "model_cache"
    # Sparse (keyword) vectors for hybrid search: fastembed's BM25 (TASK-07.04). Tiny (no
    # ONNX model: stopwords and a stemmer, ~5 MiB loaded). The language picks the stopword
    # list and stemmer. Changing either changes the vectors: bump profile_version.
    sparse_model: str = "Qdrant/bm25"
    sparse_language: str = "english"
    threads: int = Field(default=1, ge=1, le=64)
    # Chunks per ONNX inference call. Attention memory grows with it: measured in the
    # worker container (TASK-07.05), the process peaked at 432 MB with 4, 542 MB with 8 and
    # ~570 MB with 32 (model alone: 340 MB), while speed barely changed.
    local_batch_size: int = Field(default=4, ge=1, le=256)
    onnx_memory_arena: bool = False
    # Only used by the openai_compatible provider.
    base_url: str | None = None
    api_key: SecretStr | None = None
    timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    # Retries of 429, 5xx, timeouts and connection errors (exponential backoff with jitter,
    # honouring Retry-After up to retry_max_wait_seconds).
    max_retries: int = Field(default=3, ge=0, le=10)
    retry_max_wait_seconds: float = Field(default=20.0, gt=0, le=120)

    @property
    def profile(self) -> str:
        """Name of the current embedding profile, e.g. ``bge-small-en-v1.5__384__v2``.

        Stored on every knowledge base when it is created and fixed afterwards: vectors made
        with different models or dimensions must never be mixed (ADR-008).
        """
        model = self.model.rsplit("/", 1)[-1].lower()
        return f"{model}__{self.dimensions}__v{self.profile_version}"

    @model_validator(mode="after")
    def _check_profile_fits(self) -> Self:
        # knowledge_bases.embedding_profile and document_chunks.embedding_profile are
        # varchar(120): a longer name could not be stored (TASK-07.02).
        if len(self.profile) > PROFILE_NAME_MAX:
            raise ValueError(
                f"embedding profile name {self.profile!r} is longer than {PROFILE_NAME_MAX} "
                "characters; use a shorter embeddings.model name"
            )
        return self


class LLMSettings(BaseModel):
    # openai_compatible: any /chat/completions API. fake: scripted answers (tests, local runs
    # without a key; refused in staging/production).
    provider: Literal["openai_compatible", "fake"] = "openai_compatible"
    base_url: str = "https://api.openai.com/v1"
    api_key: SecretStr | None = None
    model: str = "gpt-4o-mini"
    timeout_seconds: float = Field(default=60.0, gt=0)
    max_output_tokens: int = Field(default=1024, ge=1)
    temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    max_retries: int = Field(default=2, ge=0, le=10)
    retry_max_wait_seconds: float = Field(default=20.0, gt=0)
    # Ask for token usage in streamed answers (stream_options.include_usage); turn off for a
    # server that rejects the option.
    stream_include_usage: bool = True


class RAGSettings(BaseModel):
    chunk_size_tokens: int = Field(default=512, ge=64, le=2048)
    chunk_overlap_tokens: int = Field(default=64, ge=0)
    top_k_dense: int = Field(default=40, ge=1, le=200)
    top_k_sparse: int = Field(default=40, ge=1, le=200)
    fused_k: int = Field(default=30, ge=1, le=200)
    # Cross-encoder reranking (TASK-09.02, ADR-034): off by default (owner's decision) until
    # the retrieval evaluation (Phase 14) shows it pays off. Measured in the backend image
    # with everything a search needs loaded: +~120 MiB (API process ~490 MiB peak), ~1 s per
    # search for 10 candidates cut to ~250 tokens with 2 threads; 30 full chunks: ~10 s and
    # 600-820 MiB.
    rerank_enabled: bool = False
    reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    rerank_top_n: int = Field(default=10, ge=1, le=200)
    rerank_max_words: int = Field(default=200, ge=10, le=2000)  # passage cut for reranking
    rerank_threads: int = Field(default=2, ge=1, le=64)
    final_k: int = Field(default=6, ge=1, le=50)
    dense_weight: float = Field(default=1.0, ge=0.0)
    sparse_weight: float = Field(default=1.0, ge=0.0)
    rrf_k: int = Field(default=60, ge=1)
    # Results scoring below this are dropped (the final score: reranker logit when reranked,
    # else the fused RRF score, or the single retriever's score). None: no threshold.
    min_score: float | None = None
    context_max_tokens: int = Field(default=6000, ge=500)
    # Follow-up condensation (TASK-10.05): the last N messages (user and assistant) given to
    # the model to make a follow-up self-contained; 0 switches it off. Each message is cut
    # to the character cap; the rewrite to the token cap.
    condense_history_messages: int = Field(default=6, ge=0, le=40)
    condense_max_chars_per_message: int = Field(default=1000, ge=50, le=20000)
    condense_max_tokens: int = Field(default=200, ge=16, le=2000)

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.chunk_overlap_tokens >= self.chunk_size_tokens:
            raise ValueError("rag.chunk_overlap_tokens must be smaller than chunk_size_tokens")
        if self.dense_weight == 0 and self.sparse_weight == 0:
            raise ValueError("rag.dense_weight and rag.sparse_weight cannot both be 0")
        if self.final_k > self.fused_k:
            raise ValueError("rag.final_k cannot exceed rag.fused_k")
        if self.rerank_top_n > self.fused_k:
            raise ValueError("rag.rerank_top_n cannot exceed rag.fused_k")
        if self.rerank_enabled and self.final_k > self.rerank_top_n:
            raise ValueError("rag.final_k cannot exceed rag.rerank_top_n when reranking")
        return self


class IngestionSettings(BaseModel):
    """Limits on turning one document into text (TASK-06.07). A document over a limit
    fails at once with a clear code; checked while extracting, so memory and time stay
    bounded however large or slow the file is."""

    # PDF pages; checked before any page is extracted.
    max_pages: int = Field(default=2000, ge=1)
    # Extracted characters (about 2,500 dense pages); counted as text is produced.
    max_characters: int = Field(default=5_000_000, ge=1000)
    # Wall-clock time for extracting and cleaning. Must stay below the job lease (the lease
    # is renewed between stages, not during one) and the Celery soft time limit.
    max_extraction_seconds: int = Field(default=240, ge=5)


class WorkerSettings(BaseModel):
    # Celery broker: Redis database 1, so queue keys never mix with rate-limit keys (db 0).
    broker_url: SecretStr = SecretStr("redis://127.0.0.1:16379/1")  # Cortex compose host port
    concurrency: int = Field(default=2, ge=1, le=64)
    # A task gets SoftTimeLimitExceeded at the soft limit (time to record the failure), and
    # is killed at the hard limit.
    task_soft_time_limit_seconds: int = Field(default=600, ge=10)
    task_time_limit_seconds: int = Field(default=660, ge=11)
    # Redis redelivers an unacknowledged task after this long. With acks_late a task is
    # acknowledged only when it finishes, so this must exceed the longest possible run, or a
    # slow but healthy task would be delivered to a second worker while still running.
    visibility_timeout_seconds: int = Field(default=3600, ge=60)
    # A RUNNING job's lease. The worker renews it while working (heartbeat); a lease that
    # runs out means the worker died, and the reconciler (TASK-05.04) takes the job back.
    job_lease_seconds: int = Field(default=300, ge=30)
    # Retry delay after a transient failure: random between 0 and
    # min(max, base * 2 ** (attempt - 1)) ("full jitter"), so retries of many jobs that
    # failed together (e.g. an LLM outage) spread out instead of arriving in waves.
    retry_backoff_base_seconds: int = Field(default=10, ge=1)
    retry_backoff_max_seconds: int = Field(default=600, ge=1)
    # Reconciler (beat, every `reconcile_interval_seconds`): re-enqueue QUEUED jobs idle
    # longer than `stale_queued_after_seconds` (their message was probably lost) and
    # RETRYING jobs idle longer than `stale_retrying_after_seconds` (must exceed the
    # largest backoff, or a job still waiting out its delay would be enqueued twice).
    reconcile_interval_seconds: int = Field(default=60, ge=10)
    stale_queued_after_seconds: int = Field(default=600, ge=60)
    stale_retrying_after_seconds: int = Field(default=900, ge=60)
    reconcile_batch_size: int = Field(default=500, ge=1, le=10_000)
    # Index consistency check (TASK-07.06): how often, and how many organizations per run
    # (picked at random, so every organization is covered over a few runs).
    index_reconcile_interval_seconds: int = Field(default=3600, ge=60)
    index_reconcile_max_organizations: int = Field(default=50, ge=1, le=10_000)
    # How long the API waits for the broker when enqueueing (Redis down → upload still
    # succeeds; the job stays QUEUED for the reconciler).
    enqueue_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    # Prometheus task metrics (TASK-13.02, ADR-055): the worker serves GET /metrics on this
    # port. None: off. No token: the port must stay inside the private network (never
    # published), like the database's.
    metrics_port: int | None = Field(default=None, ge=1, le=65535)
    metrics_host: str = "127.0.0.1"

    @model_validator(mode="after")
    def _check_limits(self) -> Self:
        if self.task_time_limit_seconds <= self.task_soft_time_limit_seconds:
            raise ValueError("worker.task_time_limit_seconds must exceed the soft limit")
        if self.visibility_timeout_seconds <= self.task_time_limit_seconds:
            raise ValueError("worker.visibility_timeout_seconds must exceed task_time_limit")
        if self.stale_retrying_after_seconds <= self.retry_backoff_max_seconds:
            raise ValueError(
                "worker.stale_retrying_after_seconds must exceed retry_backoff_max_seconds"
            )
        return self


class RateLimitSettings(BaseModel):
    # Staging/production refuse to start with rate limiting disabled.
    enabled: bool = True
    # Redis key namespace; tests use a unique prefix per test for isolation.
    key_prefix: str = Field(default="cortex:rl", pattern=r"^[a-z0-9:_-]+$")
    login_per_ip_per_minute: int = Field(default=10, ge=1)
    login_per_email_per_minute: int = Field(default=5, ge=1)
    register_per_ip_per_hour: int = Field(default=5, ge=1)
    # Uploads and reprocess requests together: each one ingests a document.
    upload_per_user_per_hour: int = Field(default=30, ge=1)
    # TASK-15.01. Password changes: each attempt tests a guess of the current password, so a
    # stolen access token must not get unlimited tries. Adding members: the answer tells
    # whether an email has an account, and anyone can be an admin of their own organization.
    password_change_per_user_per_hour: int = Field(default=10, ge=1)
    member_add_per_user_per_hour: int = Field(default=30, ge=1)
    org_create_per_user_per_hour: int = Field(default=10, ge=1)
    # Searches per user per minute (TASK-08.05): each one embeds a question.
    search_per_user_per_minute: int = Field(default=60, ge=1)
    # Questions per user (TASK-11.05): each one calls the language model, so it costs money.
    # Fails closed when Redis is down (503): this is the only per-user brake on that cost.
    ask_per_user_per_minute: int = Field(default=10, ge=1)
    ask_per_user_per_hour: int = Field(default=120, ge=1)
    # How long a rate-limit check may wait for Redis before giving up.
    redis_timeout_seconds: float = Field(default=0.5, gt=0, le=5)


class ChatSettings(BaseModel):
    # Messages (questions and answers) per conversation (TASK-11.05); then start a new one.
    max_messages_per_conversation: int = Field(default=200, ge=2, le=10_000)


class ModelPrice(BaseModel):
    """USD per million tokens, as the provider lists them."""

    input_per_million_usd: Decimal = Field(ge=0)
    output_per_million_usd: Decimal = Field(default=Decimal(0), ge=0)


class PricingSettings(BaseModel):
    """Prices for cost estimates (TASK-10.06), by model name. A dated version reported by a
    provider (gpt-4o-mini-2024-07-18) uses its base entry (gpt-4o-mini). Local providers
    (fastembed, the fake LLM) always cost 0; a paid model missing here is recorded at 0 with
    a warning. Empty by default: prices change, set the current ones from your provider.
    In the environment as JSON, e.g.
    CORTEX_PRICING__MODELS={"gpt-4o-mini": {"input_per_million_usd": "0.15",
    "output_per_million_usd": "0.60"}}"""

    models: dict[str, ModelPrice] = Field(default_factory=dict)


class MetricsSettings(BaseModel):
    """GET /metrics (Prometheus, TASK-09.04). Staging/production require a token."""

    enabled: bool = True
    # Scrapers send "Authorization: Bearer <token>". None: no check (local only).
    token: SecretStr | None = None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_nested_delimiter=ENV_NESTED_DELIMITER,
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="forbid",  # unknown CORTEX_ keys in the .env file are errors
        case_sensitive=False,
    )

    environment: Environment = Environment.DEVELOPMENT
    debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # json: one JSON object per line (machines, deployed envs). console: coloured text (local).
    log_format: Literal["json", "console"] = "json"
    # Other origins whose pages may call the API. The web app shares the API's origin and needs
    # no entry: [] is the safest value. JSON list in env vars, e.g.
    # CORTEX_CORS_ORIGINS=["https://app.example.com"]
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    # Names the API answers to (the Host header, without port), e.g.
    # CORTEX_TRUSTED_HOSTS=["app.example.com"]. "*": any; refused in staging/production.
    trusted_hosts: list[str] = Field(default_factory=lambda: ["*"], min_length=1)
    # Largest request body, except uploads (storage.max_upload_bytes). The longest valid JSON
    # request is about 30 KB.
    max_request_body_bytes: int = Field(default=256 * 1024, ge=64 * 1024, le=10 * 1024 * 1024)

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    qdrant: QdrantSettings = Field(default_factory=QdrantSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    embeddings: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    rag: RAGSettings = Field(default_factory=RAGSettings)
    rate_limit: RateLimitSettings = Field(default_factory=RateLimitSettings)
    worker: WorkerSettings = Field(default_factory=WorkerSettings)
    ingestion: IngestionSettings = Field(default_factory=IngestionSettings)
    metrics: MetricsSettings = Field(default_factory=MetricsSettings)
    pricing: PricingSettings = Field(default_factory=PricingSettings)
    chat: ChatSettings = Field(default_factory=ChatSettings)

    @field_validator("cors_origins")
    @classmethod
    def _check_origins(cls, origins: list[str]) -> list[str]:
        for origin in origins:
            # "*" would let every website send requests with the user's cookie; an entry with
            # a path or a trailing slash would silently never match.
            if not _ORIGIN.fullmatch(origin):
                raise ValueError(
                    f"{origin!r} is not an origin like https://app.example.com "
                    "(lower case, no path or trailing slash, no '*')"
                )
        return origins

    @field_validator("trusted_hosts")
    @classmethod
    def _check_hosts(cls, hosts: list[str]) -> list[str]:
        for host in hosts:
            if host != "*" and not _HOST_NAME.fullmatch(host):
                raise ValueError(
                    f"{host!r} is not a host name like app.example.com "
                    "(lower case, no scheme, port or wildcard)"
                )
        return hosts

    @model_validator(mode="before")
    @classmethod
    def _reject_unknown_environment_variables(cls, data: Any) -> Any:
        # pydantic-settings only reads variables matching known fields, so a typo such as
        # CORTEX_DATABSE__PASSWORD would otherwise be ignored and the default used silently.
        known = set(iter_env_var_names())
        unknown = sorted(
            name
            for name in (key.upper() for key in os.environ)
            if name.startswith(ENV_PREFIX) and name not in known
        )
        if unknown:
            raise ValueError(f"unknown environment variables: {', '.join(unknown)}")
        return data

    @model_validator(mode="after")
    def _check_extraction_fits_the_worker_limits(self) -> Self:
        seconds = self.ingestion.max_extraction_seconds
        if seconds >= self.worker.job_lease_seconds:
            raise ValueError(
                "ingestion.max_extraction_seconds must be below worker.job_lease_seconds"
            )
        if seconds >= self.worker.task_soft_time_limit_seconds:
            raise ValueError(
                "ingestion.max_extraction_seconds must be below worker.task_soft_time_limit_seconds"
            )
        return self

    @model_validator(mode="after")
    def _enforce_deployed_environment_rules(self) -> Self:
        if not self.environment.is_deployed:
            return self

        problems: list[str] = []
        jwt_secret = self.auth.jwt_secret.get_secret_value()
        if jwt_secret == DEV_JWT_SECRET or len(jwt_secret) < MIN_JWT_SECRET_LENGTH:
            problems.append(
                f"auth.jwt_secret must be a unique secret of at least "
                f"{MIN_JWT_SECRET_LENGTH} characters"
            )
        if self.database.password.get_secret_value() == DEV_DATABASE_PASSWORD:
            problems.append("database.password must not be the development default")
        if self.debug:
            problems.append("debug must be false")
        if any(not origin.startswith("https://") for origin in self.cors_origins):
            problems.append("cors_origins must be https:// origins, or empty")
        if "*" in self.trusted_hosts:
            problems.append("trusted_hosts must name the public host (no '*')")
        if self.storage.backend != "s3":
            problems.append("storage.backend must be 's3'")
        if not self.auth.refresh_cookie_secure:
            problems.append("auth.refresh_cookie_secure must be true")
        if not self.rate_limit.enabled:
            problems.append("rate_limit.enabled must be true")
        if self.llm.provider == "fake":
            problems.append("llm.provider must not be 'fake'")
        # The key and the customers' text would travel readable by anyone on the way.
        for name, api in (("llm", self.llm), ("embeddings", self.embeddings)):
            if api.api_key is not None and not (api.base_url or "https://").startswith("https://"):
                problems.append(f"{name}.base_url must be https:// when {name}.api_key is set")
        if self.metrics.enabled and (
            self.metrics.token is None
            or len(self.metrics.token.get_secret_value()) < MIN_JWT_SECRET_LENGTH
        ):
            problems.append(
                f"metrics.token must be set (at least {MIN_JWT_SECRET_LENGTH} characters) "
                "while metrics.enabled is true"
            )

        if problems:
            raise ValueError(
                f"unsafe configuration for environment '{self.environment}': " + "; ".join(problems)
            )
        return self


def iter_env_var_names() -> Iterator[str]:
    """Every environment variable name Settings understands, e.g. CORTEX_DATABASE__HOST."""
    for name, field in Settings.model_fields.items():
        annotation = field.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            for sub_name in annotation.model_fields:
                yield f"{ENV_PREFIX}{name}{ENV_NESTED_DELIMITER}{sub_name}".upper()
        else:
            yield f"{ENV_PREFIX}{name}".upper()


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings, loaded once. Use as a FastAPI dependency or call directly."""
    return Settings()
