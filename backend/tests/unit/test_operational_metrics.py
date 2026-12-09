"""Prometheus metrics for HTTP, language model calls, queue depth and worker tasks
(TASK-13.02, ADR-055)."""

import os
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from prometheus_client import REGISTRY, generate_latest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.api.metrics import queue_keys, refresh_queue_depth
from app.config import Settings
from app.config.settings import WorkerSettings
from app.main import create_app
from app.middleware.request_context import RequestContextMiddleware, route_label
from app.rag.llm.base import (
    ChatMessage,
    Completion,
    Delta,
    LLMRequestError,
    LLMUnavailableError,
)
from app.rag.llm.fake import FakeLLM
from app.rag.llm.metered import MeteredLLM
from app.workers import celery_app as worker_signals
from app.workers import metrics as worker_metrics
from app.workers import runtime

pytestmark = pytest.mark.anyio

MESSAGES = [ChatMessage(role="user", content="two words")]


def sample(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


# --- HTTP -----------------------------------------------------------------------------------


@pytest.fixture
async def http_app() -> AsyncIterator[FastAPI]:
    app = create_app(Settings(_env_file=None))

    @app.get("/api/v1/_test/items/{item_id}")
    async def item(item_id: str) -> dict[str, str]:
        return {"id": item_id}

    @app.get("/api/v1/_test/broken")
    async def broken() -> None:
        raise RuntimeError("kaboom")

    yield app
    await app.state.db_engine.dispose()
    await app.state.redis.aclose()
    await app.state.broker.aclose()


async def get(app: FastAPI, path: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        return await client.get(path)


def http_count(route: str, method: str = "GET") -> float:
    return sample("cortex_http_request_seconds_count", method=method, route=route)


def http_requests(route: str, status: str, method: str = "GET") -> float:
    return sample("cortex_http_requests_total", method=method, route=route, status=status)


async def test_requests_are_labelled_with_the_route_template_not_the_path(
    http_app: FastAPI,
) -> None:
    route = "/api/v1/_test/items/{item_id}"
    before = (http_count(route), http_requests(route, "200"))

    assert (await get(http_app, "/api/v1/_test/items/secret-id-123")).status_code == 200

    assert http_count(route) == before[0] + 1
    assert http_requests(route, "200") == before[1] + 1
    assert sample("cortex_http_request_seconds_sum", method="GET", route=route) > 0
    assert b"secret-id-123" not in generate_latest(REGISTRY)


async def test_a_path_without_a_route_shares_one_label(http_app: FastAPI) -> None:
    before = (http_count("unmatched"), http_requests("unmatched", "404"))

    assert (await get(http_app, "/wp-admin/no-such-page")).status_code == 404

    assert http_count("unmatched") == before[0] + 1
    assert http_requests("unmatched", "404") == before[1] + 1
    assert b"wp-admin" not in generate_latest(REGISTRY)


async def test_an_unexpected_error_is_counted_as_500(http_app: FastAPI) -> None:
    route = "/api/v1/_test/broken"
    before = http_requests(route, "500")

    assert (await get(http_app, route)).status_code == 500

    assert http_requests(route, "500") == before + 1


async def test_the_method_is_a_label(http_app: FastAPI) -> None:
    route = "/api/v1/_test/items/{item_id}"
    before = http_requests(route, "405", method="POST")

    transport = httpx.ASGITransport(app=http_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        assert (await client.post("/api/v1/_test/items/1")).status_code == 405

    assert http_requests(route, "405", method="POST") == before + 1


async def test_routes_of_included_routers_keep_their_prefix(http_app: FastAPI) -> None:
    """FastAPI records an included router's route without its prefix; the label has it."""
    documents = "/api/v1/orgs/{org_id}/knowledge-bases/{kb_id}/documents"
    before = (http_requests("/api/v1/health/live", "200"), http_requests(documents, "401"))

    assert (await get(http_app, "/api/v1/health/live")).status_code == 200
    org, kb = "0b6c4d7e-1111-4222-8333-944455556666", "0b6c4d7e-aaaa-4bbb-8ccc-9dddeeeeffff"
    response = await get(http_app, f"/api/v1/orgs/{org}/knowledge-bases/{kb}/documents")
    assert response.status_code == 401

    assert http_requests("/api/v1/health/live", "200") == before[0] + 1
    assert http_requests(documents, "401") == before[1] + 1
    assert org.encode() not in generate_latest(REGISTRY)


async def test_an_unknown_prefix_is_left_out_rather_than_risk_an_id() -> None:
    router = APIRouter()

    @router.get("/reports/{report_id}")
    async def report(tenant: str, report_id: str) -> dict[str, str]:
        return {"id": report_id}

    app = FastAPI()
    app.include_router(router, prefix="/tenants/{tenant}")
    app.add_middleware(RequestContextMiddleware, route_prefixes=("/api/v1",))
    before = http_requests("/reports/{report_id}", "200")

    assert (await get(app, "/tenants/acme-corp/reports/r-9")).status_code == 200

    assert http_requests("/reports/{report_id}", "200") == before + 1
    assert b"acme-corp" not in generate_latest(REGISTRY)


@pytest.mark.parametrize(
    ("path", "template", "label"),
    [
        ("/api/v1/health/live", "/health/live", "/api/v1/health/live"),
        ("/api/v1/orgs/o-1", "/orgs/{org_id}", "/api/v1/orgs/{org_id}"),
        ("/metrics", "/metrics", "/metrics"),
        ("/", "/", "/"),
        ("/elsewhere/x/orgs/o-1", "/orgs/{org_id}", "/orgs/{org_id}"),
        ("/api/v1/files/a/b/c", "/files/{rest:path}", "/files/{rest:path}"),
    ],
)
def test_the_route_label(path: str, template: str, label: str) -> None:
    scope = {"path": path, "route": SimpleNamespace(path=template)}
    assert route_label(scope, {"", "/api/v1"}) == label


def test_without_a_route_the_label_is_unmatched() -> None:
    assert route_label({"path": "/x"}, {""}) == "unmatched"
    assert route_label({"path": "/x", "route": SimpleNamespace(path="")}, {""}) == "unmatched"


# --- language model calls --------------------------------------------------------------------


def llm_count(call: str, outcome: str, model: str) -> float:
    return sample("cortex_llm_request_seconds_count", model=model, call=call, outcome=outcome)


def tokens(model: str, kind: str) -> float:
    return sample("cortex_llm_tokens_total", model=model, kind=kind)


async def test_a_completion_is_timed_and_its_tokens_counted() -> None:
    model = "metered-complete"
    llm = MeteredLLM(FakeLLM(model=model))
    llm.inner.queue("one two three")  # type: ignore[attr-defined]

    completion = await llm.complete(MESSAGES)

    assert completion.text == "one two three"
    assert llm_count("complete", "ok", model) == 1
    assert tokens(model, "prompt") == 2
    assert tokens(model, "completion") == 3


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (LLMUnavailableError("down"), "unavailable"),
        (LLMRequestError("bad"), "request_error"),
        (RuntimeError("bug"), "error"),
    ],
)
async def test_a_failed_completion_is_timed_with_its_outcome(
    error: Exception, outcome: str
) -> None:
    model = f"metered-fail-{outcome}"
    llm = MeteredLLM(FakeLLM(model=model))
    llm.inner.queue(error)  # type: ignore[attr-defined]

    with pytest.raises(type(error)):
        await llm.complete(MESSAGES)

    assert llm_count("complete", outcome, model) == 1
    assert llm_count("complete", "ok", model) == 0
    assert tokens(model, "prompt") == 0


async def test_a_stream_is_timed_once_and_its_tokens_counted() -> None:
    model = "metered-stream"
    llm = MeteredLLM(FakeLLM(model=model))
    llm.inner.queue("a b c d")  # type: ignore[attr-defined]

    items = [item async for item in llm.stream(MESSAGES)]

    assert [type(item) for item in items] == [Delta] * 4 + [Completion]
    assert llm_count("stream", "ok", model) == 1
    assert (tokens(model, "prompt"), tokens(model, "completion")) == (2, 4)


async def test_a_stream_closed_before_its_end_counts_as_cancelled() -> None:
    model = "metered-stream-cancel"
    llm = MeteredLLM(FakeLLM(model=model))
    stream = llm.stream(MESSAGES)

    assert isinstance(await anext(stream), Delta)
    await stream.aclose()  # type: ignore[attr-defined]

    assert llm_count("stream", "cancelled", model) == 1
    assert llm_count("stream", "ok", model) == 0


async def test_a_stream_closed_after_its_completion_counts_as_ok() -> None:
    model = "metered-stream-done"
    llm = MeteredLLM(FakeLLM(model=model))
    llm.inner.queue("x")  # type: ignore[attr-defined]
    stream = llm.stream(MESSAGES)

    assert isinstance(await anext(stream), Delta)
    assert isinstance(await anext(stream), Completion)
    await stream.aclose()  # type: ignore[attr-defined]

    assert llm_count("stream", "ok", model) == 1
    assert llm_count("stream", "cancelled", model) == 0


async def test_a_failing_stream_is_timed_with_its_outcome() -> None:
    model = "metered-stream-fail"
    llm = MeteredLLM(FakeLLM(model=model))
    llm.inner.queue(LLMUnavailableError("down"))  # type: ignore[attr-defined]

    with pytest.raises(LLMUnavailableError):
        [item async for item in llm.stream(MESSAGES)]

    assert llm_count("stream", "unavailable", model) == 1


class NoUsageLLM(FakeLLM):
    async def complete(self, messages: Any, **kwargs: Any) -> Completion:
        completion = await super().complete(messages, **kwargs)
        return Completion(
            text=completion.text,
            model="echoed-dated-version",
            usage=None,
            finish_reason=completion.finish_reason,
            latency_ms=0.0,
        )


async def test_no_usage_counts_no_tokens_and_the_configured_model_is_the_label() -> None:
    model = "metered-no-usage"
    llm = MeteredLLM(NoUsageLLM(model=model))

    await llm.complete(MESSAGES)

    assert llm_count("complete", "ok", model) == 1
    assert tokens(model, "prompt") == tokens(model, "completion") == 0
    assert llm_count("complete", "ok", "echoed-dated-version") == 0


async def test_the_wrapper_passes_everything_through() -> None:
    inner = FakeLLM(model="metered-pass")
    llm = MeteredLLM(inner)

    await llm.complete(MESSAGES, max_tokens=7, temperature=0.3)
    [item async for item in llm.stream(MESSAGES, max_tokens=9, temperature=0.1)]
    await llm.aclose()

    assert llm.model == "metered-pass"
    assert [(c.max_tokens, c.temperature, c.streamed) for c in inner.calls] == [
        (7, 0.3, False),
        (9, 0.1, True),
    ]
    assert inner.closed


def test_the_app_meters_the_configured_model() -> None:
    app = create_app(Settings(_env_file=None))
    assert isinstance(app.state.llm, MeteredLLM)


# --- queue depth --------------------------------------------------------------------------------


class FakePipeline:
    def __init__(self, broker: "FakeBroker") -> None:
        self._broker = broker
        self.commands: list[tuple[str, str]] = []

    async def __aenter__(self) -> "FakePipeline":
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    def llen(self, key: str) -> None:
        self.commands.append(("llen", key))

    def hlen(self, key: str) -> None:
        self.commands.append(("hlen", key))

    async def execute(self) -> list[int]:
        if self._broker.error is not None:
            raise self._broker.error
        self._broker.executed.append(self.commands)
        return [self._broker.sizes.get(key, 0) for _, key in self.commands]


class FakeBroker:
    def __init__(self, sizes: dict[str, int], error: BaseException | None = None) -> None:
        self.sizes = sizes
        self.error = error
        self.executed: list[list[tuple[str, str]]] = []

    async def aclose(self) -> None:
        return None

    def pipeline(self, *, transaction: bool) -> FakePipeline:
        assert transaction is False
        return FakePipeline(self)


def test_the_queue_keys_follow_kombus_priority_naming() -> None:
    assert queue_keys("cortex") == [
        "cortex",
        "cortex\x06\x163",
        "cortex\x06\x166",
        "cortex\x06\x169",
    ]


async def test_queue_depth_adds_every_priority_and_reads_unacked() -> None:
    broker = FakeBroker({"q1": 4, "q1\x06\x163": 2, "q1\x06\x169": 1, "unacked": 3})

    await refresh_queue_depth(broker, "q1")  # type: ignore[arg-type]

    assert broker.executed == [[*(("llen", k) for k in queue_keys("q1")), ("hlen", "unacked")]]
    assert sample("cortex_queue_waiting_messages", queue="q1") == 7
    assert sample("cortex_queue_unacked_messages") == 3
    assert sample("cortex_queue_up") == 1


@pytest.mark.parametrize("error", [RedisConnectionError("refused"), OSError("unreachable")])
async def test_a_broker_that_does_not_answer_is_reported_not_raised(
    error: BaseException,
) -> None:
    await refresh_queue_depth(FakeBroker({"q2": 5}), "q2")  # type: ignore[arg-type]

    await refresh_queue_depth(FakeBroker({}, error=error), "q2")  # type: ignore[arg-type]

    assert sample("cortex_queue_up") == 0
    assert sample("cortex_queue_waiting_messages", queue="q2") == 5  # the last value read


async def test_each_scrape_reads_the_queue_depth(http_app: FastAPI) -> None:
    await http_app.state.broker.aclose()
    http_app.state.broker = FakeBroker({"cortex": 11, "unacked": 2})

    text = (await get(http_app, "/metrics")).text

    assert 'cortex_queue_waiting_messages{queue="cortex"} 11.0' in text
    assert "cortex_queue_unacked_messages 2.0" in text
    assert "cortex_queue_up 1.0" in text
    assert "cortex_http_request_seconds" in text
    assert "cortex_llm_request_seconds" in text


async def test_a_scrape_still_answers_when_the_broker_is_down(http_app: FastAPI) -> None:
    await http_app.state.broker.aclose()
    http_app.state.broker = FakeBroker({}, error=RedisConnectionError("refused"))

    response = await get(http_app, "/metrics")

    assert response.status_code == 200
    assert "cortex_queue_up 0.0" in response.text


# --- worker tasks ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "retval", "outcome"),
    [
        ("SUCCESS", "SUCCEEDED", "succeeded"),
        ("SUCCESS", "FAILED", "failed"),
        ("SUCCESS", "RETRY", "retry"),
        ("SUCCESS", "SKIPPED", "skipped"),
        ("SUCCESS", "LOST", "lost"),
        ("SUCCESS", None, "success"),
        ("SUCCESS", {"purged": 3}, "success"),
        ("SUCCESS", "some text", "success"),
        ("FAILURE", None, "failure"),
        (None, None, "unknown"),
    ],
)
def test_the_task_outcome_is_the_jobs_when_there_is_one(
    state: str | None, retval: object, outcome: str
) -> None:
    assert worker_metrics.task_outcome(state, retval) == outcome


def task_count(task: str, outcome: str) -> float:
    return sample("cortex_task_seconds_count", task=task, outcome=outcome)


def test_a_finished_task_is_timed_by_name_and_outcome() -> None:
    task = SimpleNamespace(name="cortex.test_metrics_task")
    before = task_count(task.name, "succeeded")

    worker_signals._task_started(task_id="t-1", task=task)
    worker_signals._task_finished(task_id="t-1", task=task, state="SUCCESS", retval="SUCCEEDED")

    assert task_count(task.name, "succeeded") == before + 1
    assert sample("cortex_task_seconds_sum", task=task.name, outcome="succeeded") >= 0


def test_a_task_that_never_started_is_not_timed() -> None:
    task = SimpleNamespace(name="cortex.test_metrics_unstarted")

    worker_signals._task_finished(task_id="t-never", task=task, state="SUCCESS", retval=None)

    assert task_count(task.name, "success") == 0


@pytest.fixture
def no_multiprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(worker_metrics.MULTIPROC_ENV, raising=False)


def test_the_worker_serves_only_its_task_metrics_and_its_process(no_multiprocess: None) -> None:
    worker_metrics.observe_task("cortex.test_served", "success", 0.2)

    text = generate_latest(worker_metrics.served_registry()).decode()

    assert 'cortex_task_seconds_count{outcome="success",task="cortex.test_served"}' in text
    assert "process_resident_memory_bytes" in text or os.name == "nt"  # Linux only
    assert "cortex_http_request_seconds" not in text
    assert "cortex_retrieval_seconds" not in text
    assert "python_gc" not in text


@pytest.fixture
def multiprocess_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(worker_metrics.MULTIPROC_ENV, str(tmp_path))
    return tmp_path


def test_in_multiprocess_mode_the_pool_processes_files_are_summed(
    multiprocess_dir: Path,
) -> None:
    """What the pool's processes wrote: written here with the multiprocess value class, as
    a pool process would, under two process ids."""
    from prometheus_client import values

    original = values.ValueClass
    for pid in (101, 202):
        values.ValueClass = values.MultiProcessValue(  # type: ignore[no-untyped-call]
            process_identifier=lambda pid=pid: pid
        )
        try:
            from prometheus_client import CollectorRegistry, Histogram

            histogram = Histogram(
                "cortex_task_seconds",
                "test",
                ["task", "outcome"],
                buckets=worker_metrics.TASK_BUCKETS,
                registry=CollectorRegistry(),
            )
            histogram.labels(task="cortex.mp", outcome="success").observe(1.0)
        finally:
            values.ValueClass = original

    text = generate_latest(worker_metrics.served_registry()).decode()

    assert 'cortex_task_seconds_count{outcome="success",task="cortex.mp"} 2.0' in text
    assert sorted(p.name for p in multiprocess_dir.iterdir()) == [
        "histogram_101.db",
        "histogram_202.db",
    ]

    worker_metrics.process_exited(101)  # histograms have no live files: nothing is removed
    assert len(list(multiprocess_dir.iterdir())) == 2


def test_without_multiprocess_mode_an_exited_process_needs_nothing(
    no_multiprocess: None,
) -> None:
    worker_metrics.process_exited(12345)  # must not fail


def test_the_metrics_server_starts_only_with_a_port(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[tuple[int, str]] = []
    monkeypatch.setattr(
        worker_metrics, "start_metrics_server", lambda port, host: started.append((port, host))
    )
    settings = Settings(_env_file=None)
    monkeypatch.setattr(runtime, "current_settings", lambda: settings)

    worker_signals._start_metrics_server()
    assert started == []

    with_port = Settings(
        _env_file=None, worker=WorkerSettings(metrics_port=9101, metrics_host="10.0.0.5")
    )
    monkeypatch.setattr(runtime, "current_settings", lambda: with_port)
    worker_signals._start_metrics_server()
    assert started == [(9101, "10.0.0.5")]


def test_the_worker_metrics_settings_default_to_off_and_localhost() -> None:
    worker = Settings(_env_file=None).worker
    assert (worker.metrics_port, worker.metrics_host) == (None, "127.0.0.1")
    with pytest.raises(ValueError, match="metrics_port"):
        WorkerSettings(metrics_port=0)
