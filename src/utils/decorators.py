from functools import wraps

from flask import current_app, jsonify, request
from flask_jwt_extended import get_jwt_identity, verify_jwt_in_request

from ..extensions import db
from ..models.api_key import SCOPE_GRANTS
from ..models.user import User
from ..runtime.api_key_context import remember_api_key


def not_found():
    """The 404 for a record the caller may not see. It is byte-for-byte the response for a record that does
    not exist, so an id cannot be probed to learn what exists on another team."""
    return jsonify({"error": "Not found"}), 404


def get_current_user_or_401(allow_api_key_scope=None):
    """
    Fetch current user from JWT identity or return a 401 error response.
    Returns:
        tuple: (user, error_response) where one is None
        - On success: (User, None)
        - On failure: (None, (error_json, status))

    allow_api_key_scope (G6): when given, an X-Api-Key header whose scope grants it authenticates
    the request instead of a JWT ("write" grants "read" too). The route's decorator must be
    @jwt_or_api_key_required (below), not the plain @jwt_required(), so a request with a key and
    no JWT is not rejected before this function gets to look at the key. A route that does not
    pass this argument is closed to keys.

    Precedence: when a request carries both a valid JWT and an X-Api-Key header on a route that
    accepts keys, the key decides the caller and the JWT does not identify anyone. (The
    optional JWT check that runs before this function can still reject a malformed token.)
    Clients that send both should expect the key's owner and scope to apply.
    """
    if allow_api_key_scope is not None:
        api_key_header = request.headers.get("X-Api-Key")
        if api_key_header:
            from ..services.api_keys import resolve_api_key

            key = resolve_api_key(api_key_header)
            if key is None:
                return None, (jsonify({"error": "Invalid or revoked API key"}), 401)
            if allow_api_key_scope not in SCOPE_GRANTS.get(key.scope, ()):
                return None, (jsonify({"error": "This API key's scope does not permit this"}), 403)
            if not key.user or not key.user.is_active:
                return None, (jsonify({"error": "Account is disabled"}), 403)
            remember_api_key(key.id)
            return key.user, None

    try:
        user_id = int(get_jwt_identity())
    except (ValueError, TypeError):
        return None, (jsonify({"error": "Invalid authentication"}), 401)

    user = db.session.get(User, user_id)
    if not user:
        return None, (jsonify({"error": "User not found"}), 401)

    if not user.is_active:
        return None, (jsonify({"error": "Account is disabled"}), 403)

    return user, None


def jwt_or_api_key_required(f):
    """
    G6: a route that accepts either a normal JWT access token or an X-Api-Key header (checked
    inside the view via get_current_user_or_401(allow_api_key_scope=...)). With an X-Api-Key header
    a JWT is optional, but still validated if one is present (so a garbage or refresh token is
    refused). Without the header this is exactly @jwt_required().
    """

    @wraps(f)
    def wrapper(*args, **kwargs):
        verify_jwt_in_request(optional=bool(request.headers.get("X-Api-Key")))
        return current_app.ensure_sync(f)(*args, **kwargs)

    wrapper.accepts_api_key = True  # read by the rate limiter (extensions.api_key_user_key)
    return wrapper


def role_required(roles):
    """
    Decorator to require specific roles.
    Reuses get_current_user_or_401() to avoid duplicating JWT/user lookup logic.
    Usage: @role_required(['admin', 'manager'])
    """

    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            user, error_response = get_current_user_or_401()
            if error_response:
                return error_response

            if user.role not in roles:
                return (
                    jsonify({"error": "Insufficient permissions", "required_roles": roles}),
                    403,
                )

            return f(*args, **kwargs)

        return wrapper

    return decorator
