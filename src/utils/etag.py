"""
G6: ETag / If-Match for optimistic concurrency on PUT. A weak ETag derived from the row's id and
updated_at (both already exist on every model this applies to) — no new column, so it costs
nothing to add and nothing to migrate.
"""

import hashlib


def compute_etag(entity):
    """A weak ETag that changes whenever entity's row does (id + updated_at)."""
    raw = f"{entity.id}:{entity.updated_at.isoformat()}"
    return 'W/"' + hashlib.sha256(raw.encode()).hexdigest()[:16] + '"'


def if_match_mismatch(request, entity):
    """
    True if the request carries an If-Match header that does not match entity's current ETag —
    the caller last read a version of the row that something else has since changed. No
    If-Match header means no precondition was asked for, so it is never a mismatch.
    """
    if_match = request.headers.get("If-Match")
    if not if_match:
        return False
    return if_match != compute_etag(entity)
