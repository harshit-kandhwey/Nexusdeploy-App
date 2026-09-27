"""
Queue-depth gauges for a Prometheus scrape: what an autoscaler (a KEDA Prometheus trigger) or an alert reads.

The counts are read from Redis when a scrape arrives, so each scrape is current and nothing is stored per
process. The module imports no other part of ``src`` on purpose: the gunicorn master loads it by path to serve
the internal metrics port, and importing the ``src`` package there would load the whole app before the fork.
"""

import logging

from kombu.transport.redis import Channel
from prometheus_client.core import GaugeMetricFamily
from redis import Redis
from redis.exceptions import RedisError

log = logging.getLogger(__name__)

# The same defaults as Config.CELERY_BROKER_URL and Config.CELERY_TASK_QUEUE; a test pins that they agree.
DEFAULT_BROKER_URL = "redis://localhost:6379/0"
DEFAULT_QUEUE = "celery"


def queue_list_keys(queue_name):
    """
    Every Redis list that holds waiting tasks for a queue. Kombu's Redis transport keeps a queue as a list named
    after it, and a task published with a priority goes to a separate list (name + sep + step), so all of them
    count, not just the base one.
    """
    return [queue_name] + [f"{queue_name}{Channel.sep}{step}" for step in Channel.priority_steps if step]


def dead_letter_key(queue_name):
    return f"dead_letter:{queue_name}"


class QueueDepthCollector:
    """
    Exposes three gauges for one queue. When the broker does not answer, only ``celery_queue_metrics_up`` (0) is
    reported: an unreachable broker must not look like an empty queue, or an autoscaler would scale down.
    """

    def __init__(self, broker_url, queue_name):
        self._broker_url = broker_url
        self._queue = queue_name
        self._client = None
        self._was_up = True

    def _redis(self):
        if self._client is None:
            self._client = Redis.from_url(self._broker_url, socket_connect_timeout=2, socket_timeout=2)
        return self._client

    def collect(self):
        up = GaugeMetricFamily(
            "celery_queue_metrics_up",
            "1 if the broker answered the queue-length query, 0 if it did not",
            labels=["queue"],
        )
        length = GaugeMetricFamily(
            "celery_queue_length",
            "Tasks waiting in the queue, counting its base list and every priority list",
            labels=["queue"],
        )
        dead = GaugeMetricFamily(
            "celery_dead_letter_length", "Entries in the queue's dead-letter list", labels=["queue"]
        )
        keys = queue_list_keys(self._queue)
        try:
            pipe = self._redis().pipeline(transaction=False)
            for key in keys:
                pipe.llen(key)
            pipe.llen(dead_letter_key(self._queue))
            counts = pipe.execute()
        except (RedisError, OSError) as exc:
            if self._was_up:
                log.warning("queue metrics: broker query failed: %s", exc.__class__.__name__)
            self._was_up = False
            up.add_metric([self._queue], 0)
            yield up
            return
        if not self._was_up:
            log.info("queue metrics: broker query works again")
        self._was_up = True
        up.add_metric([self._queue], 1)
        length.add_metric([self._queue], sum(counts[:-1]))
        dead.add_metric([self._queue], counts[-1])
        yield up
        yield length
        yield dead


def collector_from_env(environ):
    return QueueDepthCollector(
        environ.get("CELERY_BROKER_URL") or DEFAULT_BROKER_URL, environ.get("CELERY_TASK_QUEUE") or DEFAULT_QUEUE
    )
