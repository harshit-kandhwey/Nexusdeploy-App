"""
G6: ETag / If-Match for optimistic concurrency on PUT (and on DELETE of a time entry). A strong ETag derived
from the row's id and updated_at or, for a row with no updated_at (a time entry), its id, created_at and the
values that can change; plus whatever the response takes from other rows. No new column, so nothing to migrate.
Strong, not weak: RFC 9110 says If-Match must use strong comparison, and a weak tag can never match one.
"""

import hashlib
import json
import re
from operator import itemgetter

# One entity-tag: an optional weak marker and a quoted string, which may itself hold a comma.
_ENTITY_TAG = re.compile(r'(W/)?"[^"]*"')


def compute_etag(entity, *derived):
    """
    A strong ETag that changes whenever entity's row does (id + updated_at). Pass as `derived` any returned value
    that is counted from other rows, so that a change to it moves the tag as well. A model with no updated_at is
    stamped with created_at, so its caller must pass every column that can change.
    """
    stamp = entity.updated_at if hasattr(entity, "updated_at") else entity.created_at
    raw = ":".join([str(entity.id), stamp.isoformat(), *map(str, derived)])
    return '"' + hashlib.sha256(raw.encode()).hexdigest()[:16] + '"'


def body_fingerprint(body):
    """
    A whole response body as one `derived` value for compute_etag, for a body with many values taken from other
    rows. Lists of records are taken in id order: the database may return the same rows in a different order.
    """
    return json.dumps({key: _in_id_order(value) for key, value in body.items()}, sort_keys=True)


def _in_id_order(value):
    """A list of records sorted by id; anything else, a list of strings such as labels included, as it is."""
    if isinstance(value, list) and all(isinstance(item, dict) for item in value):
        return sorted(value, key=itemgetter("id"))
    return value


def if_match_mismatch(request, entity, *derived):
    """
    True if the request carries an If-Match header that does not match entity's current ETag —
    the caller last read a version of the row that something else has since changed. No
    If-Match header means no precondition was asked for, so it is never a mismatch.
    """
    if_match = request.headers.get("If-Match")
    # None means no precondition. An empty value is a precondition that no tag can satisfy, so it
    # is a mismatch rather than a silent unconditional write.
    if if_match is None:
        return False
    # "*" matches any current representation; otherwise the header is a list of entity-tags, and the
    # precondition holds if any one of them is the current tag. The tags are read as quoted strings, not
    # split on commas, because a quoted tag may contain one. If-Match uses strong comparison, so a weak tag
    # (W/"...") never matches.
    if if_match.strip() == "*":
        return False
    current = compute_etag(entity, *derived)
    return not any(not m.group(1) and m.group(0) == current for m in _ENTITY_TAG.finditer(if_match))
