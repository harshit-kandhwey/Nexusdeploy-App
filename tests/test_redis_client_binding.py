"""
N3: the Redis client is created when the app is built, so modules must look it up at call time. Binding it at
import (`from ..extensions import redis_client`) left the module holding None: the cache never worked in the real
app, because src.services is imported before any app exists.
"""

import importlib
from unittest.mock import MagicMock

import pytest

from src import extensions
from src.services.cache_service import CacheService


@pytest.mark.parametrize("module", ["src.api.v1.auth", "src.services.cache_service"])
def test_no_module_keeps_its_own_copy_of_the_client(module):
    assert not hasattr(importlib.import_module(module), "redis_client")


def test_the_cache_works_with_the_client_the_app_created(app):
    key = "test:n3:cache"
    with app.app_context():
        try:
            assert CacheService.set(key, {"a": 1}, expiration=30) is True
            assert CacheService.get(key) == {"a": 1}
            assert CacheService.invalidate_pattern("test:n3:*") is True
            assert CacheService.get(key) is None
        finally:
            extensions.redis_client.delete(key)


def test_the_cache_follows_a_replaced_client(app, monkeypatch):
    fake = MagicMock()
    fake.get.return_value = '{"from": "fake"}'
    monkeypatch.setattr(extensions, "redis_client", fake)

    with app.app_context():
        assert CacheService.get("k") == {"from": "fake"}


def test_the_cache_returns_nothing_and_does_not_raise_when_there_is_no_client(app, monkeypatch):
    monkeypatch.setattr(extensions, "redis_client", None)

    with app.app_context():
        assert CacheService.get("k") is None
        assert CacheService.set("k", 1) is False


def test_logout_revokes_through_the_current_client(app, client, auth_headers, monkeypatch):
    spy = MagicMock(wraps=extensions.redis_client)
    monkeypatch.setattr(extensions, "redis_client", spy)

    r = client.post("/api/v1/auth/logout", headers=auth_headers)

    assert r.status_code == 200
    assert any(call.args[0].startswith("jti_blocklist:") for call in spy.setex.call_args_list)


def test_logout_is_a_503_when_the_token_cannot_be_revoked(app, client, auth_headers, monkeypatch):
    spy = MagicMock(wraps=extensions.redis_client)
    spy.setex.side_effect = ConnectionError("redis down")
    monkeypatch.setattr(extensions, "redis_client", spy)

    r = client.post("/api/v1/auth/logout", headers=auth_headers)

    assert r.status_code == 503 and r.json == {"error": "Logout temporarily unavailable"}


def test_logout_is_a_503_when_the_family_cannot_be_revoked(app, client, auth_headers, monkeypatch):
    spy = MagicMock(wraps=extensions.redis_client)
    spy.set.side_effect = ConnectionError("redis down")
    monkeypatch.setattr(extensions, "redis_client", spy)

    assert client.post("/api/v1/auth/logout", headers=auth_headers).status_code == 503


def test_revoking_a_token_writes_to_the_current_client(app, monkeypatch):
    from src.api.v1.auth import _revoke_token

    fake = MagicMock()
    monkeypatch.setattr(extensions, "redis_client", fake)

    _revoke_token({"jti": "abc", "exp": 4102444800})

    assert fake.setex.call_args.args[0] == "jti_blocklist:abc"
