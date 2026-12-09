"""The worker's Prometheus metrics (TASK-13.02, ADR-055).

``cortex_task_seconds{task, outcome}``: how long each Celery task ran, by task name (a fixed
set) and outcome. Job tasks report the job's outcome (``succeeded``, ``failed``, ``retry``,
``skipped``, ``lost``), because a job that failed still ends its Celery task normally; other
tasks report Celery's state (``success``, ``failure``). A task killed at the hard time limit
or with its process (out of memory) records nothing: the reconciler and the job's error code
cover those.

The worker serves these on its own port (``worker.metrics_port``), since its tasks run in
other processes than the API. With Celery's prefork pool, tasks run in child processes that
are replaced (``--max-tasks-per-child``), so prometheus_client's multiprocess mode is used
when ``PROMETHEUS_MULTIPROC_DIR`` is set: each process writes its values to a file there and
the main process adds them up when scraped. The directory must be empty when the worker
starts (the compose worker uses its /tmp, a fresh tmpfs). Without it (the solo pool, tests)
the process's own registry is served.

Only the worker's metrics are served (``cortex_task_*``) plus the main process's memory and
CPU (``process_*``): the worker also imports the API's metric definitions, which would
otherwise appear as zeros.
"""

import os
from collections.abc import Iterable

from prometheus_client import (
    REGISTRY,
    CollectorRegistry,
    Histogram,
    ProcessCollector,
    multiprocess,
    start_http_server,
)
from prometheus_client.metrics_core import Metric
from prometheus_client.registry import Collector

from app.workers.base import Outcome

MULTIPROC_ENV = "PROMETHEUS_MULTIPROC_DIR"
SERVED_PREFIX = "cortex_task_"

# Tasks run from milliseconds (a skipped job, the reconciler) to the 10-minute soft limit.
TASK_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 600.0)

TASK_SECONDS = Histogram(
    "cortex_task_seconds",
    "Time a Celery task ran, by task and outcome (a job task's outcome is the job's).",
    ["task", "outcome"],
    buckets=TASK_BUCKETS,
)

_JOB_OUTCOMES = frozenset(outcome.value for outcome in Outcome)


def task_outcome(state: str | None, retval: object) -> str:
    """The job's outcome when the task returned one, otherwise Celery's state."""
    if isinstance(retval, str) and retval in _JOB_OUTCOMES:
        return retval.lower()
    return (state or "unknown").lower()


def observe_task(task: str, outcome: str, seconds: float) -> None:
    TASK_SECONDS.labels(task=task, outcome=outcome).observe(seconds)


class _OnlyWorkerMetrics(Collector):
    """The source's metric families whose name starts with ``cortex_task_``."""

    def __init__(self, source: CollectorRegistry | Collector) -> None:
        self._source = source

    def collect(self) -> Iterable[Metric]:
        for family in self._source.collect():
            if family.name.startswith(SERVED_PREFIX):
                yield family


def served_registry() -> CollectorRegistry:
    """What the worker's /metrics serves: the task metrics of every pool process (or of
    this one, without multiprocess mode) and this process's memory and CPU."""
    registry = CollectorRegistry(auto_describe=True)
    if os.environ.get(MULTIPROC_ENV):
        source = CollectorRegistry()
        multiprocess.MultiProcessCollector(source)  # type: ignore[no-untyped-call]
        registry.register(_OnlyWorkerMetrics(source))
    else:
        registry.register(_OnlyWorkerMetrics(REGISTRY))
    ProcessCollector(registry=registry)
    return registry


def start_metrics_server(port: int, host: str) -> None:
    """Serve /metrics from a thread of the worker's main process."""
    start_http_server(port, addr=host, registry=served_registry())


def process_exited(pid: int) -> None:
    """A pool process ended: its live gauges go (its counters and histograms stay summed)."""
    if os.environ.get(MULTIPROC_ENV):
        multiprocess.mark_process_dead(pid)  # type: ignore[no-untyped-call]
