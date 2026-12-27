import json
import logging
from datetime import datetime, timezone

from celery import Celery, Task
from celery.schedules import crontab
from flask import current_app, request
from flask_cors import CORS
from flask_jwt_extended import JWTManager, decode_token
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError

from .runtime import queue_metrics
from .utils.openapi import Spec

# Initialize extensions
db = SQLAlchemy()
migrate = Migrate()
jwt = JWTManager()


_USER_KEY_CACHE = "nexusdeploy.rate_limit_user_key"


def user_key():
    """
    "user:<id>" for a request carrying a valid access token, else None.

    Only the signature and expiry are checked (no database or Redis lookup), so this is cheap
    enough to run for rate limiting, and a forged token cannot mint rate-limit keys. A token
    that was revoked but has not expired still counts: the route rejects it, and it is limited
    like its owner.
    """
    # Cached on the request's environ, not on `g`: `g` lives as long as the app context, which
    # can span several requests (tests, or any caller that holds a context open).
    if _USER_KEY_CACHE in request.environ:
        return request.environ[_USER_KEY_CACHE]
    key = None
    header = request.headers.get("Authorization", "")
    if header[:7].lower() == "bearer ":
        try:
            payload = decode_token(header[7:].strip())
            if payload.get("type") == "access" and payload.get("sub"):
                key = f"user:{payload['sub']}"
        except Exception:
            key = None
    request.environ[_USER_KEY_CACHE] = key
    return key


_API_KEY_USER_CACHE = "nexusdeploy.rate_limit_api_key_user"


def api_key_user_key():
    """
    "user:<owner id>" for a usable X-Api-Key on a route that accepts keys, else None.

    This one does read the database: only a key that exists may name a budget, so a made-up key is counted by
    address like any anonymous request. The owner's budget, not the key's, so more keys do not buy more requests.
    """
    if _API_KEY_USER_CACHE in request.environ:
        return request.environ[_API_KEY_USER_CACHE]
    key = None
    header = request.headers.get("X-Api-Key")
    view = current_app.view_functions.get(request.endpoint)
    if header and getattr(view, "accepts_api_key", False):
        from .services.api_keys import find_api_key

        try:
            api_key = find_api_key(header)
            if api_key is not None and api_key.user.is_active:
                key = f"user:{api_key.user_id}"
        except SQLAlchemyError:
            db.session.rollback()
            logging.getLogger(__name__).exception("api key lookup for rate limiting failed; counted by address")
    request.environ[_API_KEY_USER_CACHE] = key
    return key


def budget_key():
    """Who the request is counted as: the key's owner (the key decides the caller), else the token's user."""
    return api_key_user_key() or user_key()


def rate_limit_key():
    """The user for a request with a valid access token or API key, else the client address."""
    return budget_key() or get_remote_address()


def default_limit():
    """Authenticated requests get the per-user budget; everyone else the per-IP default."""
    config = current_app.config
    return config["RATELIMIT_PER_USER"] if budget_key() else config["RATELIMIT_DEFAULT"]


# Requests without a valid access token or API key share per-IP limits (RATELIMIT_DEFAULT); a request with
# one is counted per user instead (RATELIMIT_PER_USER), so people behind one shared address do
# not use up each other's budget. Routes that set their own limit (login, register) keep it,
# counted per user when there is one and per IP otherwise.
# Not applied to the operational endpoints, which are marked @limiter.exempt in app.py: the
# orchestrator and Prometheus poll them far above these ceilings. Storage is Redis
# (RATELIMIT_STORAGE_URI in config/); without it the limiter silently degrades to per-process memory.
limiter = Limiter(key_func=rate_limit_key, default_limits=[default_limit])
cors = CORS()
redis_client = None
swagger = Spec()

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
    return queue_metrics.dead_letter_key(celery.conf.task_default_queue or "celery")


def describe_error(exc):
    """
    The exception class, nothing else. A message can carry a connection string, a storage key or a task title,
    and a dead-letter list or a log line is read by more people than the request was; Celery logs the
    traceback of a failed task, which is where whoever debugs it looks.
    """
    return type(exc).__name__


def _ids_only(args):
    """The integer arguments (the ids a task is called with); text and structures are not copied."""
    return [a for a in args or () if isinstance(a, int) and not isinstance(a, bool)]


def record_dead_letter(task_name, task_id, args, kwargs, exc):
    """
    Append a failed task to a capped Redis list; never raises. The entry holds the task name and id, the
    integer arguments and a short description of the error: not the keyword arguments or text arguments
    (a webhook task carries a task title), which stay out of Redis. `kwargs` is accepted for the caller's
    signature and deliberately not stored.
    """
    logger = logging.getLogger(__name__)
    logger.error("Task %s[%s] failed permanently: %s", task_name, task_id, describe_error(exc))
    if redis_client is None:
        return
    try:
        entry = json.dumps(
            {
                "task": task_name,
                "id": task_id,
                "args": _ids_only(args),
                "error": describe_error(exc),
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
        # Ephemeral-Deploy's docs/design-decisions.md#per-slot-celery-queues-close-the-worker-version-skew-gap.
        task_default_queue=app.config["CELERY_TASK_QUEUE"],
        # The API imports its tasks lazily inside view functions, so nothing in a worker
        # process would ever register them and every message would be discarded as an
        # unregistered task. A worker imports these modules at start-up.
        imports=(
            "src.tasks.email_tasks",
            "src.tasks.scan_tasks",
            "src.tasks.scheduled_tasks",
            "src.tasks.webhook_tasks",
        ),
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
        # F3: beat's own schedule (G5 added refresh-workload-analytics). A single beat
        # instance must be enforced by the orchestrator (S7) — two would each fire these
        # on schedule, duplicating digests and purges. Every task here is safe to run
        # more than once anyway (each is a fresh query against current state, not a delta).
        beat_schedule={
            "send-due-soon-digest": {
                "task": "tasks.send_due_soon_digest",
                "schedule": crontab(hour=8, minute=0),
            },
            "flag-overdue-tasks": {
                "task": "tasks.flag_overdue_tasks",
                "schedule": crontab(hour=8, minute=15),
            },
            "purge-old-notifications": {
                "task": "tasks.purge_old_notifications",
                "schedule": crontab(hour=3, minute=0),
            },
            "cleanup-stale-attachment-scans": {
                "task": "tasks.cleanup_stale_attachment_scans",
                "schedule": crontab(minute="*/15"),
            },
            "retry-pending-deletions": {
                "task": "tasks.retry_pending_deletions",
                "schedule": crontab(minute="*/15"),
            },
            "refresh-workload-analytics": {
                "task": "tasks.refresh_workload_analytics",
                "schedule": crontab(minute="*/10"),
            },
        },
    )

    class ContextTask(celery.Task):
        def __call__(self, *args, **kwargs):
            with app.app_context():
                return self.run(*args, **kwargs)

    celery.Task = ContextTask
    return celery
