import json

from flask import current_app

from .. import extensions


def _redis():
    # Looked up on every call: the client is created when the app is built, after this module is imported.
    return extensions.redis_client


class CacheService:
    @staticmethod
    def get(key):
        """Get value from cache"""
        try:
            value = _redis().get(key)
            return json.loads(value) if value else None
        except Exception as e:
            # cache is best-effort; a Redis blip must never fail the request
            current_app.logger.error(f"Cache get error: {e}")
            return None

    @staticmethod
    def set(key, value, expiration=3600):
        """Set value in cache with expiration (default 1 hour)"""
        try:
            _redis().setex(key, expiration, json.dumps(value))
            return True
        except Exception as e:
            # cache is best-effort; a Redis blip must never fail the request
            current_app.logger.error(f"Cache set error: {e}")
            return False

    @staticmethod
    def delete(key):
        """Delete key from cache"""
        try:
            _redis().delete(key)
            return True
        except Exception as e:
            # cache is best-effort; a Redis blip must never fail the request
            current_app.logger.error(f"Cache delete error: {e}")
            return False

    @staticmethod
    def invalidate_pattern(pattern):
        """Delete all keys matching pattern"""
        try:
            keys = _redis().keys(pattern)
            if keys:
                _redis().delete(*keys)
            return True
        except Exception as e:
            # cache is best-effort; a Redis blip must never fail the request
            current_app.logger.error(f"Cache invalidate error: {e}")
            return False
