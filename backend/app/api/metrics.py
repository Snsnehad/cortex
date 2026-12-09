"""GET /metrics: Prometheus exposition (TASK-09.04, TASK-13.02).

Each scrape first reads the Celery queue's depth from the broker (``cortex_queue_*``); a
broker that does not answer gives ``cortex_queue_up 0``, not an error.

Outside /api/v1 (scrapers expect /metrics); in the OpenAPI schema like every route (the
tenant-isolation registry finds routes there; nothing may hide from it). With
``metrics.token`` set, a scraper must send ``Authorization: Bearer <token>`` (compared in
constant time); staging and production refuse to start without one (settings). Without a
token (local development) anyone who reaches the port can read it, so it must stay off
public routes either way (API_SPECIFICATION: Operational).
"""

import hmac

from fastapi import APIRouter, Request, Response
from prometheus_client import Gauge
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.errors import AuthenticationError
from app.core.metrics import exposition
from app.dependencies.settings import SettingsDep
from app.workers.queue import DEFAULT_QUEUE

METRICS_PATH = "/metrics"

# --- the Celery queue (TASK-13.02), read from the broker at each scrape -------------------------

QUEUE_WAITING = Gauge(
    "cortex_queue_waiting_messages",
    "Tasks waiting in the broker for a worker (all priority levels).",
    ["queue"],
)
QUEUE_UNACKED = Gauge(
    "cortex_queue_unacked_messages",
    "Tasks a worker has taken and not yet finished (running, or waiting for a retry delay); "
    "a worker that dies returns them to the queue.",
)
QUEUE_UP = Gauge(
    "cortex_queue_up",
    "1 if the broker answered the last scrape's queue-depth read, 0 if it did not (the two "
    "queue gauges then keep their previous values).",
)

# Kombu's Redis transport (5.x): a queue is one list per priority step, the first named like
# the queue and the others "<queue>\x06\x16<priority>"; taken messages sit in a hash.
_PRIORITY_STEPS = (0, 3, 6, 9)
_PRIORITY_SEPARATOR = "\x06\x16"
_UNACKED_KEY = "unacked"


def queue_keys(queue: str) -> list[str]:
    return [
        queue if step == 0 else f"{queue}{_PRIORITY_SEPARATOR}{step}" for step in _PRIORITY_STEPS
    ]


async def refresh_queue_depth(broker: Redis, queue: str) -> None:
    """Read the queue's depth from the broker into the gauges. A broker that does not answer
    is reported (`cortex_queue_up 0`), never an error: the rest of the scrape still matters."""
    try:
        async with broker.pipeline(transaction=False) as pipe:
            for key in queue_keys(queue):
                pipe.llen(key)
            pipe.hlen(_UNACKED_KEY)
            *waiting, unacked = await pipe.execute()
    except (RedisError, OSError):
        QUEUE_UP.set(0)
        return
    QUEUE_WAITING.labels(queue=queue).set(sum(waiting))
    QUEUE_UNACKED.set(unacked)
    QUEUE_UP.set(1)


router = APIRouter()


@router.get(METRICS_PATH, tags=["operations"])
async def metrics(request: Request, settings: SettingsDep) -> Response:
    token = settings.metrics.token
    if token is not None:
        sent = request.headers.get("authorization", "")
        expected = f"Bearer {token.get_secret_value()}"
        if not hmac.compare_digest(sent.encode(), expected.encode()):
            raise AuthenticationError("A valid metrics token is required.")
    await refresh_queue_depth(request.app.state.broker, DEFAULT_QUEUE)
    body, content_type = exposition()
    return Response(content=body, media_type=content_type)
