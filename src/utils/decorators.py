from functools import wraps

from flask import jsonify, request
from flask_jwt_extended import get_jwt_identity, jwt_required

from ..extensions import db
from ..models.user import User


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

    allow_api_key_scope (G6): when given, an X-Api-Key header of that scope authenticates the
    request instead of a JWT. The route's decorator must be @jwt_required(optional=True) in
    that case (see jwt_or_api_key_required below), not the plain @jwt_required(), so a request
    with neither a JWT nor a key is not rejected before this function gets to look at the key.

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
            if key.scope != allow_api_key_scope:
                return None, (jsonify({"error": "This API key's scope does not permit this"}), 403)
            if not key.user or not key.user.is_active:
                return None, (jsonify({"error": "Account is disabled"}), 403)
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
    inside the view via get_current_user_or_401(allow_api_key_scope=...)). @jwt_required(optional=True)
    validates a JWT if one is present (so a garbage or refresh token is still refused) but does
    not reject a request that has none, leaving that decision to get_current_user_or_401.
    """

    @jwt_required(optional=True)
    @wraps(f)
    def wrapper(*args, **kwargs):
        return f(*args, **kwargs)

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
