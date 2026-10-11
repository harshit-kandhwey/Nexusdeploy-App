from unittest.mock import MagicMock

from src.models.types import utcnow
from src.utils.pagination import decode_cursor, encode_cursor, paginate


def _fake_paginated_query(total_items, page, per_page):
    """A stand-in for Flask-SQLAlchemy's Pagination object, carrying only
    the attributes paginate() reads."""
    result = MagicMock()
    result.items = list(range(min(per_page, max(total_items - (page - 1) * per_page, 0))))
    result.total = total_items
    result.pages = max((total_items + per_page - 1) // per_page, 1)
    result.page = page
    result.has_next = page * per_page < total_items
    result.has_prev = page > 1
    return result


def test_paginate_shapes_the_expected_keys():
    query = MagicMock()
    query.paginate.return_value = _fake_paginated_query(total_items=5, page=1, per_page=20)

    result = paginate(query, page=1, per_page=20)

    assert set(result.keys()) == {"items", "total", "pages", "current_page", "has_next", "has_prev"}
    assert result["total"] == 5
    assert result["current_page"] == 1
    assert result["has_next"] is False
    assert result["has_prev"] is False


def test_paginate_caps_per_page_at_100():
    """A caller asking for per_page=99999 must not reach the DB with that
    value uncapped — this is the one real guarantee this module makes."""
    query = MagicMock()
    query.paginate.return_value = _fake_paginated_query(total_items=500, page=1, per_page=100)

    paginate(query, page=1, per_page=99999)

    _, kwargs = query.paginate.call_args
    assert kwargs["per_page"] == 100


def test_paginate_does_not_cap_a_request_under_the_limit():
    """The cap must be a ceiling, not a fixed override — proves the guard
    isn't silently forcing every request to 100 regardless of input."""
    query = MagicMock()
    query.paginate.return_value = _fake_paginated_query(total_items=500, page=1, per_page=10)

    paginate(query, page=1, per_page=10)

    _, kwargs = query.paginate.call_args
    assert kwargs["per_page"] == 10


def test_paginate_passes_error_out_false():
    """error_out=False means an out-of-range page returns an empty page
    instead of raising a 404 inside a helper meant to be reusable — a
    caller wanting the 404 behavior would need its own check."""
    query = MagicMock()
    query.paginate.return_value = _fake_paginated_query(total_items=0, page=1, per_page=20)

    paginate(query, page=999, per_page=20)

    _, kwargs = query.paginate.call_args
    assert kwargs["error_out"] is False


# ── parse_pagination: the one place the query string is read ─────────────────

import pytest  # noqa: E402

from src.extensions import db  # noqa: E402
from src.models.project import Project  # noqa: E402
from src.models.task import Task  # noqa: E402
from src.models.team import Team  # noqa: E402
from src.models.user import User  # noqa: E402
from src.utils.pagination import parse_pagination  # noqa: E402

PARSE_CASES = [
    ({}, (1, 20)),
    ({"page": "3", "per_page": "7"}, (3, 7)),
    ({"page": "0"}, (1, 20)),
    ({"page": "-4"}, (1, 20)),
    ({"page": "abc"}, (1, 20)),
    ({"page": ""}, (1, 20)),
    ({"page": "2.5"}, (1, 20)),
    ({"per_page": "0"}, (1, 20)),
    ({"per_page": "-5"}, (1, 20)),
    ({"per_page": "abc"}, (1, 20)),
    ({"per_page": "100"}, (1, 100)),
    ({"per_page": "101"}, (1, 100)),
    ({"per_page": "99999"}, (1, 100)),
    ({"page": " 2 ", "per_page": " 3 "}, (2, 3)),
]


@pytest.mark.parametrize("args,expected", PARSE_CASES)
def test_parse_pagination(args, expected):
    assert parse_pagination(args) == expected


@pytest.fixture
def six_of_everything(app, client, admin_headers):
    """An admin sees every row: 6 teams, 6 projects, 6 tasks, 6 users (with the admin and the tester)."""
    with app.app_context():
        admin = User.query.filter_by(username="adminuser").first()
        team = Team.query.first()
        for i in range(5):
            db.session.add(Team(name=f"team-{i}"))
        projects = [Project(name=f"p{i}", team_id=team.id) for i in range(6)]
        db.session.add_all(projects)
        db.session.commit()
        db.session.add_all([Task(title=f"t{i}", project_id=projects[0].id, creator_id=admin.id) for i in range(6)])
        for i in range(4):
            u = User(email=f"u{i}@x.com", username=f"user{i}", full_name="U", team_id=team.id)
            u.set_password("password123")
            db.session.add(u)
        db.session.commit()
    return admin_headers


ENDPOINTS = [
    ("/api/v1/projects", "projects"),
    ("/api/v1/tasks", "tasks"),
    ("/api/v1/teams", "teams"),
    ("/api/v1/users", "users"),
]


@pytest.mark.parametrize("path,key", ENDPOINTS)
@pytest.mark.parametrize(
    "query",
    [
        "",
        "?page=0",
        "?page=abc",
        "?per_page=0",
        "?per_page=-1",
        "?per_page=abc",
        "?per_page=3",
        "?page=2&per_page=4",
        "?page=99&per_page=5",
        "?per_page=500",
    ],
)
def test_every_list_endpoint_reads_the_query_string_the_same_way(client, six_of_everything, path, key, query):
    from werkzeug.datastructures import MultiDict

    args = MultiDict(part.split("=") for part in query.lstrip("?").split("&") if part)
    page, per_page = parse_pagination(args)

    body = client.get(path + query, headers=six_of_everything).json

    total = body["total"]
    assert body["current_page"] == page
    assert len(body[key]) == max(0, min(per_page, total - (page - 1) * per_page))


# ── cursor pagination (G7) ─────────────────────────────────────────────────────


def test_encode_decode_cursor_round_trips():
    now = utcnow()
    token = encode_cursor(now, 42)

    decoded_iso, decoded_id = decode_cursor(token)

    assert decoded_id == 42
    assert decoded_iso == now.isoformat()


def test_decode_cursor_rejects_garbage():
    assert decode_cursor("not-a-real-cursor!!!") is None


def test_decode_cursor_rejects_a_well_formed_but_unrelated_string():
    import base64

    token = base64.urlsafe_b64encode(b"no-pipe-separator-here").decode("ascii")
    assert decode_cursor(token) is None


def test_cursor_paginate_does_not_skip_a_row_when_created_at_ties(app):
    """Direct, deterministic test of the shared helper: real timestamps can collide (bulk
    inserts, low-resolution clocks), and only the id tiebreaker keeps a keyset walk from
    silently skipping a tied row. Uses Team since it needs no other model to set up."""
    from src.utils.pagination import cursor_paginate

    with app.app_context():
        teams = [Team(name=f"tie-team-{i}") for i in range(4)]
        db.session.add_all(teams)
        db.session.commit()
        tied_at = utcnow()
        for t in teams:
            t.created_at = tied_at
        db.session.commit()
        team_ids = {t.id for t in teams}

        seen_ids = set()
        cursor = None
        query = Team.query.filter(Team.id.in_(team_ids))
        for _ in range(10):
            if cursor is None:
                # First hop has no cursor yet -- seed it from the first row directly, the same
                # way an offset-mode first page hands a client its first next_cursor.
                first_page = query.order_by(Team.created_at.desc(), Team.id.desc()).limit(1).all()
                seen_ids.update(t.id for t in first_page)
                cursor = encode_cursor(first_page[0].created_at, first_page[0].id)
                continue
            items, next_cursor, error_message = cursor_paginate(query, Team, cursor, per_page=1)
            assert error_message is None
            seen_ids.update(t.id for t in items)
            cursor = next_cursor
            if cursor is None:
                break

    assert seen_ids == team_ids  # every tied-timestamp row was visited, none skipped


def test_cursor_walk_through_all_tasks_visits_each_exactly_once(client, six_of_everything):
    seen_ids = []
    cursor = None
    for hop in range(10):  # generous upper bound; 6 tasks at per_page=2 should finish in 3 hops
        query = f"?per_page=2&cursor={cursor}" if cursor else "?per_page=2"
        body = client.get(f"/api/v1/tasks{query}", headers=six_of_everything).json
        if hop > 0:
            assert "total" not in body  # cursor mode (every hop after the first) has no total/pages/current_page
        seen_ids.extend(t["id"] for t in body["tasks"])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert cursor is None  # the walk terminated, not the loop bound
    assert len(seen_ids) == len(set(seen_ids)) == 6  # no duplicate, no missed row


def test_an_invalid_cursor_is_400(client, six_of_everything):
    r = client.get("/api/v1/tasks?cursor=not-valid", headers=six_of_everything)
    assert r.status_code == 400


def test_cursor_does_not_skip_a_row_when_created_at_ties(app, client, admin_headers):
    """Real timestamps can collide (bulk-imported rows, low-resolution clocks); the cursor must
    fall back to the id tiebreaker within a tie, or a row can be silently skipped."""
    with app.app_context():
        admin = User.query.filter_by(username="adminuser").first()
        team = Team.query.first()
        project = Project(name="Tie Project", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        tasks = [Task(title=f"tie-{i}", project_id=project.id, creator_id=admin.id) for i in range(4)]
        db.session.add_all(tasks)
        db.session.commit()
        # Force an identical created_at on every row -- the id tiebreaker is the only thing
        # that can still order and page through them correctly.
        tied_at = utcnow()
        for t in tasks:
            t.created_at = tied_at
        db.session.commit()
        task_ids = {t.id for t in tasks}
        project_id = project.id

    seen_ids = []
    cursor = None
    for _ in range(10):
        query = f"?per_page=1&cursor={cursor}" if cursor else "?per_page=1"
        body = client.get(f"/api/v1/tasks{query}&project_id={project_id}", headers=admin_headers).json
        seen_ids.extend(t["id"] for t in body["tasks"])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert set(seen_ids) & task_ids == task_ids  # every tied-timestamp row was visited


def test_offset_mode_response_carries_a_next_cursor_too(client, six_of_everything):
    """A client can discover cursor mode from an ordinary page=1 response, without having
    asked for cursor pagination first."""
    r = client.get("/api/v1/tasks?per_page=2", headers=six_of_everything)
    assert r.status_code == 200
    assert r.json["next_cursor"] is not None


def test_the_last_page_has_no_next_cursor(client, six_of_everything):
    r = client.get("/api/v1/tasks?per_page=100", headers=six_of_everything)  # one page holds all 6
    assert r.status_code == 200
    assert r.json["next_cursor"] is None


# ── cursor pagination on the other list endpoints (G7, shared cursor_paginate helper) ────────

CURSOR_ENDPOINTS = [
    ("/api/v1/projects", "projects"),
    ("/api/v1/teams", "teams"),
    ("/api/v1/users", "users"),
]


@pytest.mark.parametrize("path,key", CURSOR_ENDPOINTS)
def test_cursor_walk_visits_every_row_exactly_once(client, six_of_everything, path, key):
    seen_ids = []
    cursor = None
    for _ in range(10):  # generous upper bound for 6 rows at per_page=2
        query = f"?per_page=2&cursor={cursor}" if cursor else "?per_page=2"
        body = client.get(f"{path}{query}", headers=six_of_everything).json
        seen_ids.extend(row["id"] for row in body[key])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert cursor is None  # the walk terminated, not the loop bound
    assert len(seen_ids) == len(set(seen_ids)) == 6  # no duplicate, no missed row


@pytest.mark.parametrize("path", [p for p, _ in CURSOR_ENDPOINTS])
def test_an_invalid_cursor_on_other_endpoints_is_400(client, six_of_everything, path):
    r = client.get(f"{path}?cursor=not-valid", headers=six_of_everything)
    assert r.status_code == 400


@pytest.mark.parametrize("path", [p for p, _ in CURSOR_ENDPOINTS])
def test_offset_mode_on_other_endpoints_also_carries_a_next_cursor(client, six_of_everything, path):
    r = client.get(f"{path}?per_page=2", headers=six_of_everything)
    assert r.status_code == 200
    assert r.json["next_cursor"] is not None


@pytest.mark.parametrize("stamp", ["2026-01-01T00:00:00", "2026-01-01 00:00:00", "2026-01-01"])
def test_a_cursor_timestamp_without_a_time_zone_is_refused(app, stamp):
    """CodeRabbit 26: encode_cursor always writes an offset, so one without it was not produced here."""
    import base64

    from src.models.team import Team
    from src.utils.pagination import cursor_paginate

    token = base64.urlsafe_b64encode(f"{stamp}|1".encode()).decode()
    with app.app_context():
        items, next_cursor, error = cursor_paginate(Team.query, Team, token, per_page=5)

    assert (items, next_cursor, error) == (None, None, "cursor is invalid")


def test_a_cursor_this_app_produced_is_still_accepted(app):
    from datetime import datetime, timezone

    from src.models.team import Team
    from src.utils.pagination import cursor_paginate

    token = encode_cursor(datetime(2026, 1, 1, tzinfo=timezone.utc), 1)
    with app.app_context():
        items, _, error = cursor_paginate(Team.query, Team, token, per_page=5)

    assert error is None and items == []
