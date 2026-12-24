"""Tests for app.config.settings (TASK-01.03)."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.config.settings import (
    DEV_DATABASE_PASSWORD,
    DEV_JWT_SECRET,
    REPO_ROOT,
    Environment,
    Settings,
    get_settings,
    iter_env_var_names,
)

ENV_EXAMPLE = REPO_ROOT / ".env.example"
EXAMPLE_VAR_PATTERN = re.compile(r"^#?\s*(CORTEX_[A-Z0-9_]+)=", re.MULTILINE)


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Tests must not see the developer's real CORTEX_* variables."""
    import os

    for key in list(os.environ):
        if key.upper().startswith("CORTEX_"):
            monkeypatch.delenv(key)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def make_settings(**overrides: Any) -> Settings:
    """Settings from defaults + overrides only (no .env file)."""
    return Settings(_env_file=None, **overrides)


def safe_production_overrides(**changes: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "environment": "production",
        "debug": False,
        "cors_origins": ["https://app.example.com"],
        "trusted_hosts": ["app.example.com"],
        "database": {"password": "a-strong-production-db-password"},
        "storage": {"backend": "s3", "s3_bucket": "cortex-prod-documents"},
        "auth": {"jwt_secret": "p" * 48, "refresh_cookie_secure": True},
        "metrics": {"token": "m" * 32},
    }
    config.update(changes)
    return config


# --- development defaults ----------------------------------------------------------------


def test_development_defaults_load_without_any_configuration() -> None:
    settings = make_settings()

    assert settings.environment is Environment.DEVELOPMENT
    assert settings.debug is False
    assert settings.storage.backend == "local"
    assert settings.database.url == "postgresql+psycopg://cortex:cortex@127.0.0.1:15432/cortex"


def test_environment_variables_configure_nested_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORTEX_DATABASE__HOST", "db.internal")
    monkeypatch.setenv("CORTEX_RAG__FINAL_K", "4")
    monkeypatch.setenv("CORTEX_CORS_ORIGINS", '["http://localhost:3000"]')

    settings = make_settings()

    assert settings.database.host == "db.internal"
    assert settings.rag.final_k == 4
    assert settings.cors_origins == ["http://localhost:3000"]


def test_real_environment_variables_override_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("CORTEX_DATABASE__HOST=from-file\nCORTEX_LOG_LEVEL=DEBUG\n")
    monkeypatch.setenv("CORTEX_DATABASE__HOST", "from-environment")

    settings = Settings(_env_file=env_file)

    assert settings.database.host == "from-environment"
    assert settings.log_level == "DEBUG"


# --- typos fail loudly --------------------------------------------------------------------


def test_unknown_environment_variable_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORTEX_DATABSE__PASSWORD", "typo")

    with pytest.raises(ValidationError, match="CORTEX_DATABSE__PASSWORD"):
        make_settings()


def test_unknown_key_in_env_file_is_rejected(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("CORTEX_LOG_LEVL=DEBUG\n")

    with pytest.raises(ValidationError, match="log_levl"):
        Settings(_env_file=env_file)


# --- deployed environments ----------------------------------------------------------------


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_deployed_environment_accepts_safe_configuration(environment: str) -> None:
    settings = make_settings(**safe_production_overrides(environment=environment))

    assert settings.environment.is_deployed


def test_deployed_environment_needs_no_cors_origin() -> None:
    # The web app shares the API's origin: no other origin at all is the safest setting.
    settings = make_settings(**safe_production_overrides(cors_origins=[]))

    assert settings.cors_origins == []


@pytest.mark.parametrize(
    "changes",
    [
        {"cors_origins": ["*"]},
        {"cors_origins": ["null"]},
        {"cors_origins": ["https://app.example.com/"]},
        {"cors_origins": ["https://App.example.com"]},
        {"cors_origins": ["https://*.example.com"]},
        {"trusted_hosts": []},
        {"trusted_hosts": ["https://app.example.com"]},
        {"trusted_hosts": ["app.example.com:443"]},
        {"trusted_hosts": ["*.example.com"]},
    ],
)
def test_an_origin_or_host_that_could_never_match_or_matches_all_is_refused_everywhere(
    changes: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError, match=r"cors_origins|trusted_hosts"):
        make_settings(**changes)


@pytest.mark.parametrize(
    ("changes", "expected_problem"),
    [
        pytest.param(
            {"auth": {"jwt_secret": DEV_JWT_SECRET, "refresh_cookie_secure": True}},
            "auth.jwt_secret",
            id="default-jwt-secret",
        ),
        pytest.param(
            {"auth": {"jwt_secret": "too-short", "refresh_cookie_secure": True}},
            "auth.jwt_secret",
            id="short-jwt-secret",
        ),
        pytest.param(
            {"database": {"password": DEV_DATABASE_PASSWORD}},
            "database.password",
            id="default-db-password",
        ),
        pytest.param({"debug": True}, "debug must be false", id="debug-on"),
        pytest.param({"cors_origins": ["*"]}, "cors_origins", id="wildcard-cors"),
        pytest.param({"cors_origins": ["http://app.example.com"]}, "cors_origins", id="http-cors"),
        pytest.param({"trusted_hosts": ["*"]}, "trusted_hosts", id="any-host"),
        pytest.param({"storage": {"backend": "local"}}, "storage.backend", id="local-storage"),
        pytest.param(
            {"auth": {"jwt_secret": "p" * 48, "refresh_cookie_secure": False}},
            "refresh_cookie_secure",
            id="insecure-cookie",
        ),
        pytest.param({"rate_limit": {"enabled": False}}, "rate_limit.enabled", id="rate-limit-off"),
        pytest.param({"metrics": {}}, "metrics.token", id="metrics-without-token"),
        pytest.param({"llm": {"provider": "fake"}}, "llm.provider", id="fake-llm"),
        pytest.param(
            {"llm": {"base_url": "http://llm.example/v1", "api_key": "k"}},
            "llm.base_url",
            id="llm-key-over-http",
        ),
        pytest.param(
            {"embeddings": {"base_url": "http://emb.example/v1", "api_key": "k"}},
            "embeddings.base_url",
            id="embeddings-key-over-http",
        ),
        pytest.param({"metrics": {"token": "m" * 31}}, "metrics.token", id="short-metrics-token"),
    ],
)
def test_production_refuses_unsafe_configuration(
    changes: dict[str, Any], expected_problem: str
) -> None:
    with pytest.raises(ValidationError, match=re.escape(expected_problem)):
        make_settings(**safe_production_overrides(**changes))


def test_production_accepts_a_model_server_without_a_key_on_the_private_network() -> None:
    llm = {"base_url": "http://ollama:11434/v1"}

    assert make_settings(**safe_production_overrides(llm=llm)).llm.api_key is None


def test_production_with_only_defaults_reports_every_problem_at_once() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(environment="production")

    message = str(exc_info.value)
    for problem in ("auth.jwt_secret", "database.password", "storage.backend", "cookie"):
        assert problem in message


@pytest.mark.parametrize("environment", ["development", "test"])
def test_non_deployed_environments_allow_development_defaults(environment: str) -> None:
    settings = make_settings(environment=environment, debug=True)

    assert not settings.environment.is_deployed


# --- secrets ------------------------------------------------------------------------------


def test_secrets_are_masked_in_repr_and_serialisation() -> None:
    settings = make_settings(
        database={"password": "db-pass-visible?"},
        llm={"api_key": "sk-visible-key"},
    )

    rendered = repr(settings) + str(settings) + settings.model_dump_json()

    for secret in ("db-pass-visible?", "sk-visible-key", DEV_JWT_SECRET):
        assert secret not in rendered


def test_database_url_escapes_special_characters_in_credentials() -> None:
    settings = make_settings(database={"user": "app@cortex", "password": "p@ss/w:rd#1"})

    assert settings.database.url.startswith(
        "postgresql+psycopg://app%40cortex:p%40ss%2Fw%3Ard%231@"
    )


# --- group-level validation ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("rag", "expected_problem"),
    [
        ({"chunk_size_tokens": 256, "chunk_overlap_tokens": 256}, "chunk_overlap_tokens"),
        ({"dense_weight": 0, "sparse_weight": 0}, "cannot both be 0"),
        ({"final_k": 40, "fused_k": 30}, "final_k cannot exceed"),
    ],
)
def test_inconsistent_rag_settings_are_rejected(rag: dict[str, Any], expected_problem: str) -> None:
    with pytest.raises(ValidationError, match=expected_problem):
        make_settings(rag=rag)


def test_s3_storage_requires_a_bucket() -> None:
    with pytest.raises(ValidationError, match="s3_bucket is required"):
        make_settings(storage={"backend": "s3"})


# --- .env.example stays in sync -----------------------------------------------------------


def test_env_example_documents_every_setting_and_nothing_else() -> None:
    documented = set(EXAMPLE_VAR_PATTERN.findall(ENV_EXAMPLE.read_text(encoding="utf-8")))
    known = set(iter_env_var_names())

    assert known - documented == set(), "settings missing from .env.example"
    assert documented - known == set(), ".env.example lists variables Settings does not know"


def test_env_example_is_a_valid_development_configuration() -> None:
    from_example = Settings(_env_file=ENV_EXAMPLE)

    assert from_example.model_dump() == make_settings().model_dump()


# --- accessor -----------------------------------------------------------------------------


def test_get_settings_is_cached_per_process() -> None:
    assert get_settings() is get_settings()


def test_production_may_switch_metrics_off_instead_of_protecting_them() -> None:
    settings = make_settings(**safe_production_overrides(metrics={"enabled": False}))
    assert settings.metrics.enabled is False
    assert make_settings(**safe_production_overrides()).metrics.enabled is True
