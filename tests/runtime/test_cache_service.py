import json
from unittest.mock import patch

from src.services.cache_service import CacheService

# The client is looked up on src.extensions at call time (it is created when the app is built), so that is
# what these tests patch.


def test_get_returns_deserialized_value(app):
    with app.app_context(), patch("src.extensions.redis_client") as mock_redis:
        mock_redis.get.return_value = json.dumps({"a": 1})
        result = CacheService.get("some-key")
    assert result == {"a": 1}


def test_get_returns_none_on_cache_miss(app):
    """The ternary exists specifically so a miss doesn't call json.loads(None)."""
    with app.app_context(), patch("src.extensions.redis_client") as mock_redis:
        mock_redis.get.return_value = None
        result = CacheService.get("missing-key")
    assert result is None


def test_get_swallows_redis_exception_and_returns_none(app):
    with app.app_context(), patch("src.extensions.redis_client") as mock_redis:
        mock_redis.get.side_effect = Exception("boom")
        result = CacheService.get("some-key")
    assert result is None


def test_set_serializes_and_calls_setex_with_expiration(app):
    with app.app_context(), patch("src.extensions.redis_client") as mock_redis:
        ok = CacheService.set("key", {"a": 1}, expiration=60)
    mock_redis.setex.assert_called_once_with("key", 60, json.dumps({"a": 1}))
    assert ok is True


def test_set_default_expiration_is_one_hour(app):
    with app.app_context(), patch("src.extensions.redis_client") as mock_redis:
        CacheService.set("key", "value")
    args, _ = mock_redis.setex.call_args
    assert args[1] == 3600


def test_set_swallows_exception_and_returns_false(app):
    with app.app_context(), patch("src.extensions.redis_client") as mock_redis:
        mock_redis.setex.side_effect = Exception("boom")
        ok = CacheService.set("key", "value")
    assert ok is False


def test_delete_calls_redis_delete_and_returns_true(app):
    with app.app_context(), patch("src.extensions.redis_client") as mock_redis:
        ok = CacheService.delete("key")
    mock_redis.delete.assert_called_once_with("key")
    assert ok is True


def test_delete_swallows_exception_and_returns_false(app):
    with app.app_context(), patch("src.extensions.redis_client") as mock_redis:
        mock_redis.delete.side_effect = Exception("boom")
        ok = CacheService.delete("key")
    assert ok is False


def test_the_blocking_keys_scan_is_gone():
    """invalidate_pattern used KEYS, which blocks Redis while it scans every key; nothing called it."""
    assert not hasattr(CacheService, "invalidate_pattern")
