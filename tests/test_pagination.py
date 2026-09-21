from unittest.mock import MagicMock

from src.utils.pagination import paginate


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
