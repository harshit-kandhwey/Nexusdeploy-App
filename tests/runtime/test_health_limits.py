"""/health is unauthenticated and queries the database and Redis, so it is limited per client address and its
answer is reused for a few seconds. Probes poll every few seconds at most, far below both."""

import random
from unittest.mock import patch

import pytest

from src import create_app
from src.config import TestingConfig
from src.extensions import db


@pytest.fixture
def limited_app(monkeypatch):
    """An app with rate limiting on (memory storage) and /health allowed 3 requests a minute."""
    monkeypatch.setattr(TestingConfig, "RATELIMIT_ENABLED", True)
    monkeypatch.setattr(TestingConfig, "RATELIMIT_STORAGE_URI", "memory://")
    app = create_app("testing")
    app.config["HEALTH_RATE_LIMIT"] = "3 per minute"
    app.config["HEALTH_CACHE_SECONDS"] = 0
    from src.extensions import limiter

    limiter.reset()
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


def _get(client, ip):
    return client.get("/health", environ_base={"REMOTE_ADDR": ip})


def _fresh_ip():
    """An address no other test has used: counters kept by the limiter's storage cannot carry over."""
    return f"10.{random.randint(1, 254)}.{random.randint(1, 254)}.{random.randint(1, 254)}"


def test_health_is_limited_per_client_address(limited_app):
    client = limited_app.test_client()
    ip = _fresh_ip()

    codes = [_get(client, ip).status_code for _ in range(4)]

    assert 429 not in codes[:3] and codes[3] == 429


def test_one_clients_flood_does_not_use_up_anothers_budget(limited_app):
    client = limited_app.test_client()
    flooder, other = _fresh_ip(), _fresh_ip()
    for _ in range(5):
        _get(client, flooder)

    assert _get(client, flooder).status_code == 429
    assert _get(client, other).status_code != 429


def test_the_default_budget_is_far_above_probe_rates(app):
    assert app.config["HEALTH_RATE_LIMIT"] == "60 per minute"
    assert app.config["HEALTH_CACHE_SECONDS"] == 5


def test_a_second_call_inside_the_window_reuses_the_answer(app, client):
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.ping.return_value = True
        first = client.get("/health")
        second = client.get("/health")

    assert first.status_code == second.status_code == 200 and second.json == first.json
    assert mock_redis.ping.call_count == 1  # the second call did not touch Redis


def test_a_failing_answer_is_reused_with_its_status(app, client):
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.ping.side_effect = Exception("redis down")
        first = client.get("/health")
        second = client.get("/health")

    assert first.status_code == second.status_code == 503
    assert mock_redis.ping.call_count == 1


def test_the_answer_is_checked_again_once_the_window_has_passed(app, client):
    with patch("src.extensions.redis_client") as mock_redis, patch("src.app.time.monotonic") as clock:
        mock_redis.ping.return_value = True
        clock.return_value = 1000.0
        client.get("/health")
        clock.return_value = 1004.9
        client.get("/health")  # still inside 5 seconds
        clock.return_value = 1005.1
        client.get("/health")

    assert mock_redis.ping.call_count == 2


def test_a_cache_of_zero_seconds_checks_every_time(app, client):
    app.config["HEALTH_CACHE_SECONDS"] = 0
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.ping.return_value = True
        client.get("/health")
        client.get("/health")

    assert mock_redis.ping.call_count == 2


def _flood(client, ip, n=70):
    with patch("src.extensions.redis_client") as mock_redis:
        mock_redis.ping.return_value = True
        return [_get(client, ip).status_code for _ in range(n)]


@pytest.mark.parametrize("ip", ["127.0.0.1", "127.9.9.9", "::1"])
def test_loopback_callers_are_exempt_from_the_health_limit(limited_app, ip):
    """The container check runs on the task itself every 30 s; on a shared limiter store every co-located task
    would otherwise share one 127.0.0.1 budget and be reported unhealthy."""
    assert set(_flood(limited_app.test_client(), ip)) == {200}


def test_other_addresses_are_still_limited_after_the_limit(limited_app):
    codes = _flood(limited_app.test_client(), "10.0.0.5")

    assert codes[:3] == [200] * 3 and set(codes[3:]) == {429}


@pytest.mark.parametrize("ip", ["192.168.1.10", "172.16.0.4", "not-an-address", ""])
def test_private_and_unparsable_addresses_are_not_exempt(limited_app, ip):
    codes = _flood(limited_app.test_client(), ip, n=6)

    assert 429 in codes
