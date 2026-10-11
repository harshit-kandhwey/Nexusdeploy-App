"""SA-22: /ready runs two database statements and a Redis ping, for any caller. Its answer is reused for
READY_CACHE_SECONDS per process (a failing answer too, for the same window); /live stays uncached."""

from unittest.mock import patch

import pytest

from src import create_app
from src.config import parse_env_settings


def test_the_default_window_is_five_seconds(app):
    assert app.config["READY_CACHE_SECONDS"] == 5


@pytest.mark.parametrize(
    "raw,fragment",
    [("-1", "between 0 and 3600"), ("3601", "between 0 and 3600"), ("soon", "must be an integer")],
)
def test_a_bad_window_is_refused_by_name(raw, fragment):
    _values, errors = parse_env_settings({"READY_CACHE_SECONDS": raw})

    assert errors and errors[0].startswith("READY_CACHE_SECONDS") and fragment in errors[0]


def test_the_environment_sets_the_window(monkeypatch):
    monkeypatch.setenv("READY_CACHE_SECONDS", "0")

    assert create_app("testing").config["READY_CACHE_SECONDS"] == 0


def test_ten_calls_inside_the_window_check_the_dependencies_once(app, client):
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.ping.return_value = True
        codes = [client.get("/ready").status_code for _ in range(10)]

    assert len(set(codes)) == 1
    assert mock_redis.ping.call_count == 1


def test_a_failing_answer_is_reused_with_its_status(app, client):
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.ping.side_effect = Exception("redis down")
        first = client.get("/ready")
        second = client.get("/ready")

    assert first.status_code == second.status_code == 503
    assert second.json == first.json
    assert mock_redis.ping.call_count == 1


def test_the_answer_is_checked_again_once_the_window_has_passed(app, client):
    with patch("src.extensions.redis_client") as mock_redis, patch("src.app.time.monotonic") as clock:
        mock_redis.ping.return_value = True
        clock.return_value = 1000.0
        client.get("/ready")
        clock.return_value = 1004.9
        client.get("/ready")
        clock.return_value = 1005.1
        client.get("/ready")

    assert mock_redis.ping.call_count == 2


def test_a_window_of_zero_checks_every_time(app, client):
    app.config["READY_CACHE_SECONDS"] = 0
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.ping.return_value = True
        client.get("/ready")
        client.get("/ready")

    assert mock_redis.ping.call_count == 2


def test_each_app_keeps_its_own_answer():
    first, second = create_app("testing"), create_app("testing")
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.ping.return_value = True
        first.test_client().get("/ready")
        second.test_client().get("/ready")

    assert mock_redis.ping.call_count == 2
