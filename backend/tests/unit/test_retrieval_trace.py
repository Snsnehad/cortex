"""The retrieval trace and its metrics (TASK-09.04), and GET /metrics."""

import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import structlog
from fastapi import FastAPI
from prometheus_client import REGISTRY

from app.config import Settings
from app.config.settings import MetricsSettings
from app.main import create_app
from app.rag.retrieval.trace import RetrievalTrace

pytestmark = pytest.mark.anyio


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(time, "perf_counter", fake)  # the module the trace reads it from
    return fake


def sample(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def stage_count(stage: str, mode: str) -> float:
    return sample("cortex_retrieval_stage_seconds_count", stage=stage, mode=mode)


def stage_sum(stage: str, mode: str) -> float:
    return sample("cortex_retrieval_stage_seconds_sum", stage=stage, mode=mode)


def searches(mode: str, outcome: str) -> float:
    return sample("cortex_retrieval_searches_total", mode=mode, outcome=outcome)


def dropped() -> float:
    return sample("cortex_retrieval_dropped_hits_total")


# --- the trace ------------------------------------------------------------------------------


def test_stages_are_timed_in_order_and_rounded(clock: Clock) -> None:
    trace = RetrievalTrace()
    with trace.stage("scope"):
        clock.now += 0.01234
    trace.add("dense_embed", 7.06)
    assert trace.stages_ms == {"scope": 12.3, "dense_embed": 7.1}
    assert list(trace.stages_ms) == ["scope", "dense_embed"]


def test_a_failing_stage_is_still_timed(clock: Clock) -> None:
    trace = RetrievalTrace()

    def failing_stage() -> None:
        with trace.stage("hydrate"):
            clock.now += 0.5
            raise RuntimeError("database gone")

    with pytest.raises(RuntimeError):
        failing_stage()
    assert trace.stages_ms == {"hydrate": 500.0}


def test_the_total_runs_from_the_start_of_the_trace(clock: Clock) -> None:
    trace = RetrievalTrace()
    clock.now += 0.25
    trace.finish(mode="dense", rerank=False, outcome="hits")
    assert (trace.total_ms, trace.outcome) == (250.0, "hits")


# --- metrics --------------------------------------------------------------------------------


def test_finishing_records_every_stage_and_the_search(clock: Clock) -> None:
    before = {
        "fuse": stage_count("fuse", "sparse"),
        "fuse_sum": stage_sum("fuse", "sparse"),
        "hydrate": stage_count("hydrate", "sparse"),
        "hydrate_sum": stage_sum("hydrate", "sparse"),
        "other_mode": stage_count("fuse", "dense"),
        "total": sample("cortex_retrieval_seconds_count", mode="sparse", rerank="true"),
        "total_sum": sample("cortex_retrieval_seconds_sum", mode="sparse", rerank="true"),
        "hits": searches("sparse", "hits"),
        "no_hits": searches("sparse", "no_hits"),
    }
    trace = RetrievalTrace()
    trace.add("fuse", 2.0)
    trace.add("hydrate", 30.0)
    clock.now += 0.04

    trace.finish(mode="sparse", rerank=True, outcome="hits")

    assert stage_count("fuse", "sparse") == before["fuse"] + 1
    assert stage_sum("fuse", "sparse") == pytest.approx(before["fuse_sum"] + 0.002)  # seconds
    assert stage_count("hydrate", "sparse") == before["hydrate"] + 1
    assert stage_sum("hydrate", "sparse") == pytest.approx(before["hydrate_sum"] + 0.030)
    assert stage_count("fuse", "dense") == before["other_mode"]
    assert sample("cortex_retrieval_seconds_count", mode="sparse", rerank="true") == (
        before["total"] + 1
    )
    assert sample("cortex_retrieval_seconds_sum", mode="sparse", rerank="true") == (
        pytest.approx(before["total_sum"] + 0.04)
    )
    assert searches("sparse", "hits") == before["hits"] + 1
    assert searches("sparse", "no_hits") == before["no_hits"]


def test_the_rerank_label_is_lowercase_text(clock: Clock) -> None:
    before = sample("cortex_retrieval_seconds_count", mode="hybrid", rerank="false")
    RetrievalTrace().finish(mode="hybrid", rerank=False, outcome="no_hits")
    assert sample("cortex_retrieval_seconds_count", mode="hybrid", rerank="false") == before + 1


def test_dropped_hits_are_counted(clock: Clock) -> None:
    before = dropped()
    trace = RetrievalTrace()
    trace.counts["dropped"] = 3
    trace.finish(mode="dense", rerank=False, outcome="hits")
    none_dropped = RetrievalTrace()
    none_dropped.counts["dropped"] = 0
    none_dropped.finish(mode="dense", rerank=False, outcome="hits")
    assert dropped() == before + 3


def test_a_trace_is_recorded_once(clock: Clock) -> None:
    before = searches("dense", "error")
    trace = RetrievalTrace()
    trace.add("scope", 1.0)
    clock.now += 0.1
    trace.finish(mode="dense", rerank=False, outcome="error")
    clock.now += 5
    trace.finish(mode="dense", rerank=False, outcome="hits")
    assert searches("dense", "error") == before + 1
    assert (trace.total_ms, trace.outcome) == (100.0, "error")


# --- GET /metrics ---------------------------------------------------------------------------


@pytest.fixture
async def make_client() -> AsyncIterator[Any]:
    apps: list[FastAPI] = []

    def build(**metrics: Any) -> httpx.AsyncClient:
        app = create_app(Settings(_env_file=None, metrics=MetricsSettings(**metrics)))
        apps.append(app)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")

    yield build
    for app in apps:
        await app.state.db_engine.dispose()
        await app.state.redis.aclose()
        await app.state.broker.aclose()


async def test_metrics_are_exposed_in_the_prometheus_format(make_client: Any) -> None:
    RetrievalTrace().finish(mode="dense", rerank=False, outcome="no_hits")
    async with make_client() as client:
        response = await client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    text = response.text
    assert 'cortex_retrieval_searches_total{mode="dense",outcome="no_hits"}' in text
    assert "# TYPE cortex_retrieval_stage_seconds histogram" in text
    assert "cortex_retrieval_dropped_hits_total" in text


async def test_a_token_protects_the_metrics(make_client: Any) -> None:
    token = "m" * 32
    async with make_client(token=token) as client:
        missing = await client.get("/metrics")
        wrong = await client.get("/metrics", headers={"Authorization": f"Bearer {'x' * 32}"})
        bare = await client.get("/metrics", headers={"Authorization": token})
        right = await client.get("/metrics", headers={"Authorization": f"Bearer {token}"})
    assert [r.status_code for r in (missing, wrong, bare)] == [401, 401, 401]
    assert missing.json()["error"]["code"] == "UNAUTHENTICATED"
    assert token not in missing.text
    assert right.status_code == 200


async def test_metrics_can_be_switched_off(make_client: Any) -> None:
    async with make_client(enabled=False) as client:
        assert (await client.get("/metrics")).status_code == 404


async def test_the_metrics_route_is_in_the_schema_only_when_enabled(make_client: Any) -> None:
    """Visible like every route (the tenant-isolation registry reads the schema)."""
    async with make_client() as client:
        enabled = (await client.get("/api/v1/openapi.json")).json()
    async with make_client(enabled=False) as client:
        disabled = (await client.get("/api/v1/openapi.json")).json()
    assert "/metrics" in enabled["paths"]
    assert "/metrics" not in disabled["paths"]


async def test_scrapes_are_not_logged_at_info(make_client: Any) -> None:
    client = make_client()  # builds the app, which configures logging: before the capture
    with structlog.testing.capture_logs() as logs:
        async with client:
            await client.get("/metrics")
    requests = [entry for entry in logs if entry["event"] == "http.request"]
    assert requests
    assert all(entry["log_level"] == "debug" for entry in requests)
