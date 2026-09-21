DEFAULT_PER_PAGE = 20
MAX_PER_PAGE = 100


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
    20 per page) rather than failing the request, and per_page is capped at 100.
    """
    page = _positive_int(args.get("page"), 1)
    per_page = min(_positive_int(args.get("per_page"), DEFAULT_PER_PAGE), MAX_PER_PAGE)
    return page, per_page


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
