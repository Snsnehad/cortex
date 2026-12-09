"""Queue depth read from the real broker (TASK-13.02): messages Celery published, at any
priority, are counted; nothing is left in Redis."""

import uuid

import pytest
import redis
import redis.asyncio as aredis
from prometheus_client import REGISTRY

from app.api.metrics import refresh_queue_depth
from app.config import Settings
from app.workers.queue import INGEST_TASK, create_producer

pytestmark = pytest.mark.anyio


async def test_the_depth_counts_what_celery_published_at_every_priority(
    test_settings: Settings,
) -> None:
    url = test_settings.worker.broker_url.get_secret_value()
    queue_name = f"cortex-test-{uuid.uuid4().hex}"
    producer = create_producer(test_settings)
    broker = redis.Redis.from_url(url)
    reader = aredis.Redis.from_url(url)
    try:
        producer.send_task(INGEST_TASK, args=[str(uuid.uuid4())], queue=queue_name)
        producer.send_task(INGEST_TASK, args=[str(uuid.uuid4())], queue=queue_name, priority=9)
        # The raised-priority message went to its own list, not the queue's first one.
        assert broker.llen(queue_name) == 1

        await refresh_queue_depth(reader, queue_name)

        waiting = REGISTRY.get_sample_value("cortex_queue_waiting_messages", {"queue": queue_name})
        assert waiting == 2
        assert REGISTRY.get_sample_value("cortex_queue_unacked_messages") == broker.hlen("unacked")
        assert REGISTRY.get_sample_value("cortex_queue_up") == 1
    finally:
        for key in broker.scan_iter(match=f"*{queue_name}*"):
            broker.delete(key)
        broker.close()
        await reader.aclose()
        producer.close()
