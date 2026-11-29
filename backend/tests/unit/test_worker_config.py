"""Celery configuration and the per-process worker runtime (TASK-05.01). No broker needed."""

import asyncio
import selectors
from collections.abc import Iterator
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import SecretStr, ValidationError

from app.config import Settings
from app.config.settings import IngestionSettings, WorkerSettings
from app.workers import runtime
from app.workers.celery_app import create_celery
from app.workers.tasks import PING_TASK


def settings(**worker: object) -> Settings:
    return Settings(
        _env_file=None,
        worker=WorkerSettings(**worker),  # type: ignore[arg-type]
        ingestion=IngestionSettings(max_extraction_seconds=30),
    )


def test_reliability_settings() -> None:
    conf = create_celery(settings()).conf

    # At-least-once delivery: acknowledged on completion, requeued if the process dies.
    assert conf.task_acks_late is True
    assert conf.task_reject_on_worker_lost is True
    assert conf.worker_prefetch_multiplier == 1
    # JSON only: never unpickle a message from the broker.
    assert conf.accept_content == ["json"]
    assert conf.task_serializer == "json"
    # Job state lives in PostgreSQL, not in a result backend.
    assert conf.task_ignore_result is True
    assert conf.get("result_backend") is None
    # Logging stays ours.
    assert conf.worker_hijack_root_logger is False
    assert conf.worker_redirect_stdouts is False
    assert conf.broker_connection_retry_on_startup is True


def test_limits_and_broker_come_from_settings() -> None:
    conf = create_celery(
        settings(
            broker_url=SecretStr("redis://broker.internal:6379/1"),
            concurrency=4,
            task_soft_time_limit_seconds=100,
            task_time_limit_seconds=120,
            visibility_timeout_seconds=600,
        )
    ).conf

    assert conf.broker_url == "redis://broker.internal:6379/1"
    assert conf.worker_concurrency == 4
    assert (conf.task_soft_time_limit, conf.task_time_limit) == (100, 120)
    assert conf.broker_transport_options == {"visibility_timeout": 600}


@pytest.mark.parametrize(
    ("limits", "message"),
    [
        ({"task_soft_time_limit_seconds": 60, "task_time_limit_seconds": 60}, "soft limit"),
        (
            {
                "task_soft_time_limit_seconds": 60,
                "task_time_limit_seconds": 120,
                "visibility_timeout_seconds": 120,
            },
            "visibility_timeout",
        ),
    ],
)
def test_inconsistent_limits_are_rejected(limits: dict[str, int], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        WorkerSettings(**limits)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("worker", "message"),
    [
        ({"job_lease_seconds": 240}, "job_lease_seconds"),
        (
            {"task_soft_time_limit_seconds": 240, "task_time_limit_seconds": 300},
            "task_soft_time_limit_seconds",
        ),
    ],
)
def test_extraction_must_end_before_the_lease_and_the_soft_limit(
    worker: dict[str, int], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        Settings(
            _env_file=None,
            worker=WorkerSettings(**worker),  # type: ignore[arg-type]
            ingestion=IngestionSettings(max_extraction_seconds=240),
        )
    Settings(  # one second less fits
        _env_file=None,
        worker=WorkerSettings(**worker),  # type: ignore[arg-type]
        ingestion=IngestionSettings(max_extraction_seconds=239),
    )


def test_the_broker_url_is_a_secret() -> None:
    worker = WorkerSettings(broker_url=SecretStr("redis://:hunter2@redis:6379/1"))
    assert "hunter2" not in repr(worker)


def test_ping_task_is_registered() -> None:
    app = create_celery(settings())
    app.loader.import_default_modules()
    assert PING_TASK in app.tasks


# --- per-process runtime ------------------------------------------------------------------


@pytest.fixture
def clean_runtime() -> Iterator[None]:
    runtime.configure(Settings(_env_file=None))
    yield
    for context in list(_created):
        context.runner.close()
    _created.clear()
    runtime._context = None


_created: list[runtime.WorkerContext] = []


@pytest.mark.usefixtures("clean_runtime")
def test_one_context_per_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.workers.runtime.os.getpid", lambda: 1000)
    first = runtime.get_context()
    _created.append(first)

    assert runtime.get_context() is first  # reused for every task in this process


@pytest.mark.usefixtures("clean_runtime")
def test_a_forked_child_never_reuses_its_parents_context(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.workers.runtime.os.getpid", lambda: 1000)
    parent = runtime.get_context()
    _created.append(parent)

    monkeypatch.setattr("app.workers.runtime.os.getpid", lambda: 2000)  # as after fork()
    child = runtime.get_context()
    _created.append(child)

    assert child is not parent
    assert child.engine is not parent.engine
    assert child.runner is not parent.runner


@pytest.mark.usefixtures("clean_runtime")
def test_shutdown_leaves_a_parents_context_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.workers.runtime.os.getpid", lambda: 1000)
    parent = runtime.get_context()
    _created.append(parent)
    monkeypatch.setattr("app.workers.runtime.os.getpid", lambda: 2000)

    runtime.shutdown()  # in the child: must not dispose the parent's engine or loop

    assert not parent.runner.get_loop().is_closed()


def test_the_reconciler_is_scheduled_and_its_ticks_expire() -> None:
    schedule = create_celery(settings(reconcile_interval_seconds=45)).conf.beat_schedule

    entry = schedule["reconcile-jobs"]
    assert entry["task"] == "cortex.reconcile_jobs"
    assert entry["schedule"] == 45.0
    # A tick nobody consumes (no worker running) expires instead of piling up in Redis.
    assert entry["options"]["expires"] == 45.0


def test_retrying_jobs_are_not_considered_lost_before_the_longest_backoff() -> None:
    with pytest.raises(ValidationError, match="stale_retrying_after_seconds"):
        WorkerSettings(retry_backoff_max_seconds=900, stale_retrying_after_seconds=900)


# --- the soft time limit while the loop is waiting (TASK-06.07) --------------------------


class SignalledSelector(selectors.DefaultSelector):
    """Raises SoftTimeLimitExceeded from the next select(), as Celery's signal handler does
    when the soft limit strikes while the event loop waits for I/O or a worker thread."""

    armed = False

    def select(self, timeout: float | None = None) -> Any:
        if self.armed:
            self.armed = False
            raise SoftTimeLimitExceeded()
        return super().select(timeout)


@pytest.fixture
def signalled(monkeypatch: pytest.MonkeyPatch) -> Iterator[SignalledSelector]:
    selector = SignalledSelector()
    monkeypatch.setattr(
        runtime, "_loop_factory", lambda: lambda: asyncio.SelectorEventLoop(selector)
    )
    runtime.configure(Settings(_env_file=None))
    _created.append(runtime.get_context())
    yield selector
    for context in list(_created):
        context.runner.close()
    _created.clear()
    runtime._context = None


def test_work_stranded_by_the_soft_limit_is_cancelled_with_its_reason(
    signalled: SignalledSelector,
) -> None:
    async def work(context: runtime.WorkerContext) -> tuple[str, Any]:
        signalled.armed = True
        try:
            await asyncio.sleep(0.05)  # the loop waits in select(): the "signal" strikes
        except asyncio.CancelledError as exc:
            return ("cancelled", exc.args)
        return ("finished", ())

    assert runtime.run_async(work) == ("cancelled", (runtime.SOFT_TIME_LIMIT_CANCEL,))


def test_the_stranded_work_does_not_resume_in_the_next_task(
    signalled: SignalledSelector,
) -> None:
    resumed: list[str] = []

    async def first(context: runtime.WorkerContext) -> None:
        signalled.armed = True
        try:
            await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            raise
        resumed.append("first")  # must never run

    async def second(context: runtime.WorkerContext) -> str:
        await asyncio.sleep(0.1)
        return "second"

    with pytest.raises(asyncio.CancelledError):
        runtime.run_async(first)
    assert runtime.run_async(second) == "second"
    assert resumed == []


def test_the_index_consistency_check_is_scheduled_and_its_ticks_expire() -> None:
    schedule = create_celery(settings(index_reconcile_interval_seconds=900)).conf.beat_schedule

    entry = schedule["reconcile-index"]
    assert entry["task"] == "cortex.reconcile_index"
    assert entry["schedule"] == 900.0
    assert entry["options"]["expires"] == 900.0
