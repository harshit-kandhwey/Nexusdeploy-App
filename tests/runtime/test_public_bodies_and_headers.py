"""SA-11 and SA-12: the unauthenticated bodies name no version or environment; every response carries nosniff."""

from unittest.mock import patch

import pytest

from src.extensions import db


def _health(client, redis_ok=True):
    with patch("src.extensions.redis_client") as mock_redis:
        if not redis_ok:
            mock_redis.ping.side_effect = Exception("redis down")
        return client.get("/health")


def test_health_names_no_version_or_environment(client):
    r = _health(client)

    assert r.status_code == 200
    assert set(r.json) == {"status", "database", "redis"}


def test_an_unhealthy_health_names_no_version_or_environment(client):
    r = _health(client, redis_ok=False)

    assert r.status_code == 503
    assert set(r.json) == {"status", "database", "redis"}


def test_a_database_failure_in_health_names_no_version_or_environment(client):
    with patch.object(db.session, "execute", side_effect=Exception("database down")):
        r = _health(client)

    assert r.status_code == 503
    assert set(r.json) == {"status", "database", "redis"}


def test_the_root_names_no_version_or_environment(client):
    r = client.get("/")

    assert r.status_code == 200
    assert set(r.json) == {"message", "documentation"}


@pytest.mark.parametrize("redis_ok", [True, False])
def test_ready_names_no_version_or_environment(client, redis_ok):
    with patch("src.extensions.redis_client") as mock_redis:
        if not redis_ok:
            mock_redis.ping.side_effect = Exception("redis down")
        r = client.get("/ready")

    assert "version" not in r.json and "environment" not in r.json


@pytest.mark.parametrize("path", ["/", "/live", "/health", "/ready", "/metrics", "/api/v1/doesnotexist"])
def test_every_response_says_nosniff(client, path):
    with patch("src.extensions.redis_client"):
        r = client.get(path)

    assert r.headers.get("X-Content-Type-Options") == "nosniff"


def test_an_authenticated_api_response_is_not_cached(client, auth_headers):
    r = client.get("/api/v1/tasks", headers=auth_headers)

    assert r.status_code == 200
    assert r.headers.get("Cache-Control") == "no-store"
    assert r.headers.get("X-Content-Type-Options") == "nosniff"


def test_an_api_error_and_a_login_are_not_cached_either(client):
    refused = client.get("/api/v1/tasks")
    login = client.post("/api/v1/auth/login", json={"username": "nobody", "password": "wrong"})

    assert refused.headers.get("Cache-Control") == "no-store"
    assert login.headers.get("Cache-Control") == "no-store"


def test_the_operational_endpoints_do_not_get_no_store(client):
    """/metrics keeps whatever it had: a scraper and a proxy may treat a no-store body differently."""
    with patch("src.extensions.redis_client"):
        r = client.get("/metrics")

    assert r.status_code == 200 and "Cache-Control" not in r.headers
