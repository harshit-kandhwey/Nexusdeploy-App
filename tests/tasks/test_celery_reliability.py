import json
from unittest.mock import patch

import pytest
from sqlalchemy.exc import OperationalError

from src import create_app
from src.config import parse_celery_options
from src.extensions import DEAD_LETTER_LIMIT, celery, dead_letter_key, record_dead_letter
from src.tasks import email_tasks

CELERY_ENV = (
    "CELERY_TASK_SOFT_TIME_LIMIT",
    "CELERY_TASK_TIME_LIMIT",
    "CELERY_PREFETCH_MULTIPLIER",
    "CELERY_VISIBILITY_TIMEOUT",
)


@pytest.fixture(autouse=True)
def clean_celery_env(monkeypatch):
    for name in CELERY_ENV:
        monkeypatch.delenv(name, raising=False)


# ── settings ─────────────────────────────────────────────────────────────────


def test_defaults():
    options, errors = parse_celery_options({})

    assert errors == []
    assert options == {
        "task_soft_time_limit": 30,
        "task_time_limit": 60,
        "worker_prefetch_multiplier": 1,
        "visibility_timeout": 3600,
    }


def test_environment_overrides():
    env = {
        "CELERY_TASK_SOFT_TIME_LIMIT": "100",
        "CELERY_TASK_TIME_LIMIT": "120",
        "CELERY_PREFETCH_MULTIPLIER": "4",
        "CELERY_VISIBILITY_TIMEOUT": "7200",
    }

    options, errors = parse_celery_options(env)

    assert errors == []
    assert options["task_soft_time_limit"] == 100 and options["worker_prefetch_multiplier"] == 4


@pytest.mark.parametrize(
    "env,fragment",
    [
        ({"CELERY_TASK_TIME_LIMIT": "soon"}, "CELERY_TASK_TIME_LIMIT must be an integer"),
        ({"CELERY_PREFETCH_MULTIPLIER": "0"}, "CELERY_PREFETCH_MULTIPLIER must be at least 1"),
        ({"CELERY_TASK_SOFT_TIME_LIMIT": "60"}, "SOFT_TIME_LIMIT must be lower than CELERY_TASK_TIME_LIMIT"),
        ({"CELERY_TASK_TIME_LIMIT": "3600"}, "VISIBILITY_TIMEOUT must be higher than CELERY_TASK_TIME_LIMIT"),
    ],
)
def test_invalid_settings_are_reported(env, fragment):
    _, errors = parse_celery_options(env)

    assert any(fragment in e for e in errors), errors


def test_invalid_settings_fail_startup_all_at_once(monkeypatch):
    monkeypatch.setenv("CELERY_PREFETCH_MULTIPLIER", "0")
    monkeypatch.setenv("CELERY_TASK_TIME_LIMIT", "soon")

    with pytest.raises(RuntimeError) as exc:
        create_app("testing")

    assert "CELERY_PREFETCH_MULTIPLIER" in str(exc.value) and "CELERY_TASK_TIME_LIMIT" in str(exc.value)


def test_settings_reach_celery(app):
    conf = celery.conf

    assert conf.task_acks_late is True
    assert conf.task_reject_on_worker_lost is True
    assert conf.task_soft_time_limit == 30 and conf.task_time_limit == 60
    assert conf.worker_prefetch_multiplier == 1
    assert conf.broker_transport_options["visibility_timeout"] == 3600


def test_tasks_carry_the_retry_policy(app):
    task = email_tasks.send_task_assignment_email

    assert task.retry_backoff is True and task.retry_jitter is True
    assert task.retry_backoff_max == 600 and task.max_retries == 5
    assert OperationalError in task.autoretry_for
    assert TypeError not in task.autoretry_for


# ── retry and dead-letter behaviour ─────────────────────────────────────────


@pytest.fixture
def dead_letters(app):
    with patch("src.extensions.redis_client") as fake:
        yield fake


def test_transient_failure_is_retried_then_dead_lettered(app, dead_letters):
    boom = OperationalError("SELECT 1", {}, Exception("connection reset"))

    with patch("src.tasks.email_tasks.db.session.get", side_effect=boom) as get:
        result = email_tasks.send_task_assignment_email.apply(args=(1, 1))

    assert result.failed()
    assert get.call_count == 6  # the first attempt plus max_retries (5)
    dead_letters.lpush.assert_called_once()


def test_a_bug_is_not_retried_and_is_dead_lettered(app, dead_letters):
    with patch("src.tasks.email_tasks.db.session.get", side_effect=TypeError("bad")) as get:
        result = email_tasks.send_task_assignment_email.apply(args=(1, 1))

    assert result.failed()
    assert get.call_count == 1
    key, entry = dead_letters.lpush.call_args.args
    assert key == dead_letter_key()
    body = json.loads(entry)
    assert body["task"] == "tasks.send_task_assignment_email"
    assert body["args"] == [1, 1]
    assert body["error"] == "TypeError"
    assert body["id"]


def test_a_successful_task_leaves_no_dead_letter(app, dead_letters):
    # Patched: a task class binds to the first app built in the process, and every
    # test builds its own in-memory database, so a real lookup would hit another one.
    with patch("src.tasks.email_tasks.db.session.get", return_value=None):
        result = email_tasks.send_task_assignment_email.apply(args=(999, 999))

    assert result.successful()
    dead_letters.lpush.assert_not_called()


def test_dead_letter_never_raises_when_redis_is_down(app):
    with patch("src.extensions.redis_client") as fake:
        fake.lpush.side_effect = Exception("redis down")
        record_dead_letter("t", "id-1", [], {}, ValueError("x"))  # must not raise


def test_dead_letter_list_is_capped_on_real_redis(app):
    from src import extensions

    key = dead_letter_key()
    extensions.redis_client.delete(key)
    try:
        for i in range(DEAD_LETTER_LIMIT + 5):
            record_dead_letter("t", f"id-{i}", [i], {}, ValueError("x"))

        assert extensions.redis_client.llen(key) == DEAD_LETTER_LIMIT
        newest = json.loads(extensions.redis_client.lindex(key, 0))
        assert newest["id"] == f"id-{DEAD_LETTER_LIMIT + 4}"
    finally:
        extensions.redis_client.delete(key)


def _recorded(args, kwargs, exc):
    with patch("src.extensions.redis_client") as fake:
        record_dead_letter("tasks.deliver_webhook", "id-1", args, kwargs, exc)
    return json.loads(fake.lpush.call_args.args[1])


def test_a_dead_letter_keeps_ids_but_not_text_or_keyword_arguments():
    body = _recorded(
        ["task.assigned", {"title": "Secret launch plan"}, 7, True, 2.5, 9],
        {"title": "Secret launch plan", "token": "t0ken"},
        ValueError("x"),
    )

    assert body["args"] == [7, 9]
    assert "kwargs" not in body
    assert "Secret launch plan" not in json.dumps(body) and "t0ken" not in json.dumps(body)


def test_a_dead_letter_error_is_the_exception_class_only():
    """The message can carry a connection string, a storage key or a task title: none of it is kept."""
    long_message = "postgresql://user:hunter2@db/prod refused\n" + "x" * 500
    body = _recorded([], {}, RuntimeError(long_message))

    assert body["error"] == "RuntimeError"
    assert "hunter2" not in json.dumps(body) and "postgresql" not in json.dumps(body)


def test_the_failure_log_line_is_the_same_short_description(caplog):
    with patch("src.extensions.redis_client"):
        record_dead_letter("t", "id-1", [], {}, RuntimeError("y" * 500))

    assert "yyyy" not in caplog.text and "failed permanently: RuntimeError" in caplog.text
