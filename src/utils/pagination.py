import base64
import binascii
from datetime import datetime

from sqlalchemy import and_, or_

from .validation import ValidationError

DEFAULT_PER_PAGE = 20
MAX_PER_PAGE = 100
# OFFSET grows with the page number: a page this deep is a scan of the whole table, and a huge one is an
# integer overflow (a 500) on PostgreSQL. Keyset pagination (`cursor`) has no such limit.
MAX_PAGE = 10000


def _positive_int(raw, default):
    """`raw` as an integer of at least 1, else `default` (missing, non-numeric, zero or negative)."""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value >= 1 else default


def parse_pagination(args):
    """
    (page, per_page) from a request's query string; the one place this is decided.

    A missing, non-numeric, zero or negative value falls back to the default (page 1,
    20 per page) rather than failing the request, and per_page is capped at 100. A page above
    MAX_PAGE is a 400 (ValidationError), not a silent clamp: the caller asked for rows it cannot get.
    """
    page = _positive_int(args.get("page"), 1)
    if page > MAX_PAGE:
        raise ValidationError(f"page must be at most {MAX_PAGE}; use the cursor parameter to go deeper")
    per_page = min(_positive_int(args.get("per_page"), DEFAULT_PER_PAGE), MAX_PER_PAGE)
    return page, per_page


def encode_cursor(created_at, item_id):
    """
    An opaque token for keyset pagination: the sort key (created_at, id -- the same tiebreaker
    order every list endpoint already uses) of the last item on a page, so the next page can
    resume with `WHERE (created_at, id) < (cursor_created_at, cursor_id)` instead of an OFFSET
    that drifts when rows are inserted between requests (G7).
    """
    raw = f"{created_at.isoformat()}|{item_id}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def decode_cursor(token):
    """The (created_at ISO string, id) a cursor token encodes, or None if it is not a token
    this app produced -- an invalid cursor is a 400 for the caller, never a 500 here."""
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8")
        created_at_iso, item_id = raw.rsplit("|", 1)
        return created_at_iso, int(item_id)
    except (ValueError, TypeError, binascii.Error, UnicodeDecodeError):
        return None


def cursor_paginate(query, model, cursor_token, per_page):
    """
    Keyset-paginate an already-filtered/scoped `query` of `model` rows by (created_at desc, id
    desc) -- the same tiebreaker order every list endpoint's offset pagination already uses
    (G7; introduced for GET /tasks, shared here for the other list endpoints rather than
    reimplemented per route).

    Returns (items, next_cursor, error_message). Exactly one of (items, error_message) is not
    None: error_message is set ("cursor is invalid") when cursor_token doesn't decode to a
    real token, for the caller to turn into its own 400 response -- this module stays
    Flask-response-free, the same style as validation.py. Otherwise items is the page's rows,
    ordered, and next_cursor is the token for the next page, or None on the last page.
    """
    query = query.order_by(model.created_at.desc(), model.id.desc())

    decoded = decode_cursor(cursor_token)
    if decoded is None:
        return None, None, "cursor is invalid"
    cursor_created_at_iso, cursor_id = decoded
    try:
        cursor_created_at = datetime.fromisoformat(cursor_created_at_iso)
    except ValueError:
        return None, None, "cursor is invalid"
    if cursor_created_at.tzinfo is None:
        # encode_cursor always writes an offset, so a timestamp without one was not produced here. It is refused
        # rather than read as UTC: the column is timezone-aware and a guess would compare a different instant.
        return None, None, "cursor is invalid"

    # Resume strictly after the cursor's sort position: every row that sorted after it, whether
    # by an earlier created_at or a tied created_at with a lower id. Fetch one extra row to know
    # whether a further page exists, without a separate COUNT query.
    query = query.filter(
        or_(
            model.created_at < cursor_created_at,
            and_(model.created_at == cursor_created_at, model.id < cursor_id),
        )
    )
    items = query.limit(per_page + 1).all()
    has_more = len(items) > per_page
    items = items[:per_page]
    next_cursor = encode_cursor(items[-1].created_at, items[-1].id) if has_more and items else None
    return items, next_cursor, None


def paginate(query, page=1, per_page=20):
    """Helper for pagination"""
    items = query.paginate(page=page, per_page=min(per_page, MAX_PER_PAGE), error_out=False)

    return {
        "items": items.items,
        "total": items.total,
        "pages": items.pages,
        "current_page": items.page,
        "has_next": items.has_next,
        "has_prev": items.has_prev,
    }
