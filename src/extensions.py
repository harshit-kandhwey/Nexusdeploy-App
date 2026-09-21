import json
import logging
from datetime import datetime, timezone

from celery import Celery, Task
from flasgger import Swagger
from flask_cors import CORS
from flask_jwt_extended import JWTManager
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import InterfaceError, OperationalError

# Initialize extensions
db = SQLAlchemy()
migrate = Migrate()
jwt = JWTManager()

# Default limits apply to every route that does not set its own, so the
# operational endpoints (/health, /ready, /metrics) are marked @limiter.exempt
# in app.py — ECS and Prometheus poll them far above these ceilings.
# Storage is Redis (RATELIMIT_STORAGE_URI in config.py); without it the limiter
# silently degrades to per-process memory and the limits stop being global.
limiter = Limiter(key_func=get_remote_address, default_limits=["200 per day", "50 per hour"])
cors = CORS()
redis_client = None
swagger = Swagger()

# Faults that can clear on their own. Anything else is a bug and is not retried.
TRANSIENT_ERRORS = (
    OperationalError,
    InterfaceError,
    RedisConnectionError,
    RedisTimeoutError,
    ConnectionError,
    TimeoutError,
)

DEAD_LETTER_LIMIT = 1000


def dead_letter_key():
    return f"dead_letter:{celery.conf.task_default_queue or 'celery'}"


def record_dead_letter(task_name, task_id, args, kwargs, exc):
    """Append a failed task to a capped Redis list; never raises."""
    logger = logging.getLogger(__name__)
    logger.error("Task %s[%s] failed permanently: %s: %s", task_name, task_id, type(exc).__name__, exc)
    if redis_client is None:
        return
    try:
        entry = json.dumps(
            {
                "task": task_name,
                "id": task_id,
                "args": args,
                "kwargs": kwargs,
                "error": f"{type(exc).__name__}: {exc}",
                "failed_at": datetime.now(timezone.utc).isoformat(),
            },
            default=str,
        )
        redis_client.lpush(dead_letter_key(), entry)
        redis_client.ltrim(dead_letter_key(), 0, DEAD_LETTER_LIMIT - 1)
    except Exception:
        logger.exception("Could not record dead letter for task %s[%s]", task_name, task_id)


class ReliableTask(Task):
    """
    Base class of every task, wired in through Celery(task_cls=...) so it applies
    whatever the import order (a subclass set later would miss tasks that were
    already created).

    Retry only faults that can clear on their own, with exponential backoff and
    jitter so a recovering database is not hit by every task at once. A bug
    (TypeError, KeyError, ...) fails immediately instead of retrying five times.
    """

    autoretry_for = TRANSIENT_ERRORS
    retry_backoff = True
    retry_backoff_max = 600
    retry_jitter = True
    max_retries = 5

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        # Reached only when the task has failed for good (retries exhausted, a
        # non-retryable error, or a time limit). Redis has no dead-letter queue,
        # so keep a bounded record where an operator can find it.
        record_dead_letter(self.name, task_id, args, kwargs, exc)


celery = Celery(task_cls=ReliableTask)


def init_redis(app):
    """Initialize Redis client"""
    global redis_client
    redis_client = Redis.from_url(app.config["REDIS_URL"], decode_responses=True)
    return redis_client


def init_celery(app):
    """Initialize Celery"""
    options = app.config["CELERY_OPTIONS"]
    celery.conf.update(
        broker_url=app.config["CELERY_BROKER_URL"],
        result_backend=app.config["CELERY_RESULT_BACKEND"],
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        timezone="UTC",
        enable_utc=True,
        # Every .delay() call in api/v1/*.py dispatches with no queue= kwarg,
        # so this one setting routes every producer AND consumer (a worker
        # with no -Q flag consumes exactly its own task_default_queue) —
        # no call-site changes needed. See
        # docs/design-decisions.md#per-slot-celery-queues-close-the-worker-version-skew-gap.
        task_default_queue=app.config["CELERY_TASK_QUEUE"],
        # The API imports its tasks lazily inside view functions, so nothing in a worker
        # process would ever register them and every message would be discarded as an
        # unregistered task. A worker imports these modules at start-up.
        imports=("src.tasks.email_tasks",),
        # Acknowledge after the task finishes, and put it back if the worker process
        # dies mid-task (OOM kill, pod eviction, hard time limit), so a lost worker
        # does not lose the task. The price is at-least-once delivery: tasks must be
        # idempotent. One prefetched task at a time keeps that window small.
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        task_soft_time_limit=options["task_soft_time_limit"],
        task_time_limit=options["task_time_limit"],
        worker_prefetch_multiplier=options["worker_prefetch_multiplier"],
        broker_transport_options={"visibility_timeout": options["visibility_timeout"]},
    )

    class ContextTask(celery.Task):
        def __call__(self, *args, **kwargs):
            with app.app_context():
                return self.run(*args, **kwargs)

    celery.Task = ContextTask
    return celery
