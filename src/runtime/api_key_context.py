"""Which API key, if any, authenticated the current request, so the audit log can name it."""

from flask import has_request_context, request

# On the request's environ, not on `g`: `g` lives as long as the app context, which can span several requests.
_ENVIRON_KEY = "nexusdeploy.api_key_id"


def remember_api_key(key_id):
    request.environ[_ENVIRON_KEY] = key_id


def current_api_key_id():
    """The id of the key that authenticated this request, or None (a JWT request, or no request at all)."""
    return request.environ.get(_ENVIRON_KEY) if has_request_context() else None
