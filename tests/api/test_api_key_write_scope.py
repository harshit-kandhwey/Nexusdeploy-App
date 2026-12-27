"""
The "write" API-key scope: creating tasks, comments and time entries and updating tasks, and nothing else.
"""

import re
from datetime import timedelta
from unittest.mock import patch

import pytest
from flask_jwt_extended import create_access_token

from src import create_app, extensions
from src.config import TestingConfig
from src.extensions import db, limiter
from src.models.api_key import ApiKey
from src.models.audit_log import AuditLog
from src.models.comment import Comment
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.time_entry import TimeEntry
from src.models.types import utcnow
from src.models.user import User
from src.services import api_keys

# The whole of what a key may reach, by (method, rule). Opening another route to keys is a decision to make
# here, in the open: the route sweep below fails until this list and the code agree.
READ_ROUTES = {
    ("GET", "/api/v1/search"),
    ("GET", "/api/v1/tasks/export"),
}
WRITE_ROUTES = {
    ("POST", "/api/v1/tasks"),
    ("PUT", "/api/v1/tasks/<int:task_id>"),
    ("POST", "/api/v1/tasks/<int:task_id>/comments"),
    ("POST", "/api/v1/tasks/<int:task_id>/time-entries"),
}
# Mutating routes that take no credential at all (the caller proves itself with what is in the body).
PUBLIC_ROUTES = {
    ("POST", "/api/v1/auth/register"),
    ("POST", "/api/v1/auth/register/confirm"),
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/password-reset/request"),
    ("POST", "/api/v1/auth/password-reset/confirm"),
    ("POST", "/api/v1/auth/verify-email/confirm"),
}
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}


def _new_key(client, headers, scope="write", name="k"):
    r = client.post("/api/v1/api-keys", headers=headers, json={"name": name, "scope": scope})
    assert r.status_code == 201, r.json
    return r.json


def _key_header(key):
    return {"X-Api-Key": key["key"]}


def _make_task(username, team_name=None):
    """A project and task in the user's team, or in a new team called team_name. Returns (project_id, task_id)."""
    user = User.query.filter_by(username=username).first()
    team_id = user.team_id
    if team_name:
        team = Team(name=team_name)
        db.session.add(team)
        db.session.commit()
        team_id = team.id
    project = Project(name="P", team_id=team_id)
    db.session.add(project)
    db.session.commit()
    task = Task(title="Existing", project_id=project.id, creator_id=user.id)
    db.session.add(task)
    db.session.commit()
    return project.id, task.id


@pytest.fixture
def mine(client, auth_headers):
    with client.application.app_context():
        return _make_task("testuser")


@pytest.fixture
def theirs(client, auth_headers):
    with client.application.app_context():
        return _make_task("testuser", team_name="Other Team")


def _writes(project_id, task_id):
    """One request for each writable route: (method, url, body, success status, audited entity, action)."""
    return [
        ("POST", "/api/v1/tasks", {"title": "By key", "project_id": project_id}, 201, "task", "created"),
        ("PUT", f"/api/v1/tasks/{task_id}", {"title": "Renamed"}, 200, "task", "updated"),
        ("POST", f"/api/v1/tasks/{task_id}/comments", {"content": "from a key"}, 201, "comment", "created"),
        ("POST", f"/api/v1/tasks/{task_id}/time-entries", {"minutes": 5}, 201, "time_entry", "created"),
    ]


def _state():
    """What the writable routes can change."""
    db.session.expire_all()
    return (
        sorted((t.id, t.title) for t in Task.query.all()),
        Comment.query.count(),
        TimeEntry.query.count(),
        AuditLog.query.filter(AuditLog.entity_type.in_(("task", "comment", "time_entry"))).count(),
    )


def test_a_write_key_is_opt_in(client, auth_headers):
    assert _new_key(client, auth_headers, scope="write")["scope"] == "write"
    default = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "d"}).json
    assert default["scope"] == "read"


@pytest.mark.parametrize("index", range(4), ids=["create-task", "update-task", "comment", "time-entry"])
def test_a_write_key_can_write_and_the_audit_row_names_it(app, client, auth_headers, mine, index):
    key = _new_key(client, auth_headers)
    method, url, body, expected, entity, action = _writes(*mine)[index]

    r = client.open(url, method=method, json=body, headers=_key_header(key))

    assert r.status_code == expected, r.json
    row = AuditLog.query.filter_by(entity_type=entity, action=action).one()
    assert row.user.username == "testuser"
    assert row.changes["api_key_id"] == key["id"]


@pytest.mark.parametrize("index", range(4), ids=["create-task", "update-task", "comment", "time-entry"])
def test_a_jwt_write_is_not_attributed_to_a_key(app, client, auth_headers, mine, index):
    method, url, body, expected, entity, action = _writes(*mine)[index]

    r = client.open(url, method=method, json=body, headers=auth_headers)

    assert r.status_code == expected, r.json
    assert "api_key_id" not in AuditLog.query.filter_by(entity_type=entity, action=action).one().changes


@pytest.mark.parametrize("url", ["/api/v1/search?q=existing", "/api/v1/tasks/export?format=json"])
def test_a_write_key_can_do_what_a_read_key_can(client, auth_headers, mine, url):
    r = client.get(url, headers=_key_header(_new_key(client, auth_headers)))
    assert r.status_code == 200


@pytest.mark.parametrize("index", range(4), ids=["create-task", "update-task", "comment", "time-entry"])
def test_a_read_key_cannot_write(client, auth_headers, mine, index):
    key = _new_key(client, auth_headers, scope="read")
    method, url, body, *_ = _writes(*mine)[index]
    before = _state()

    r = client.open(url, method=method, json=body, headers=_key_header(key))

    assert r.status_code == 403
    assert _state() == before


def test_a_stored_scope_nobody_knows_grants_nothing(client, auth_headers, mine):
    key = _new_key(client, auth_headers)
    db.session.get(ApiKey, key["id"]).scope = "admin"
    db.session.commit()

    assert client.get("/api/v1/search?q=existing", headers=_key_header(key)).status_code == 403
    r = client.post("/api/v1/tasks", json={"title": "x", "project_id": mine[0]}, headers=_key_header(key))
    assert r.status_code == 403


def test_every_route_is_closed_to_keys_unless_listed_here(app, client, auth_headers):
    """Deny by default: a new route that a key can reach, or one that changes data with no login, fails this."""
    key = _new_key(client, auth_headers)
    rules = [(m, rule.rule) for rule in app.url_map.iter_rules() for m in sorted(rule.methods - {"HEAD", "OPTIONS"})]
    assert (READ_ROUTES | WRITE_ROUTES | PUBLIC_ROUTES) <= set(rules), "a listed route no longer exists"

    looked_up, not_refused = set(), []
    for method, rule in rules:
        url = re.sub(r"<[^<>]+>", "999999", rule)
        with patch.object(api_keys, "resolve_api_key", wraps=api_keys.resolve_api_key) as resolve:
            status = client.open(url, method=method, headers=_key_header(key), json={}).status_code
        if resolve.called:
            looked_up.add((method, rule))
        elif method in MUTATING and (method, rule) not in PUBLIC_ROUTES and status != 401:
            not_refused.append((method, rule, status))

    assert looked_up == READ_ROUTES | WRITE_ROUTES
    assert not_refused == []


def _revoke(client, headers, key_id):
    assert client.delete(f"/api/v1/api-keys/{key_id}", headers=headers).status_code == 200


def _expire(client, headers, key_id):
    db.session.get(ApiKey, key_id).expires_at = utcnow() - timedelta(seconds=1)
    db.session.commit()


def _change_password(client, headers, key_id):
    me = client.get("/api/v1/auth/me", headers=headers).json["id"]
    body = {"current_password": "password123", "password": "a-brand-new-pass-1"}
    assert client.put(f"/api/v1/users/{me}", headers=headers, json=body).status_code == 200


@pytest.mark.parametrize("end", [_revoke, _expire, _change_password], ids=["revoked", "expired", "password-changed"])
def test_an_ended_write_key_writes_nothing(client, auth_headers, mine, end):
    key = _new_key(client, auth_headers)
    end(client, auth_headers, key["id"])
    before = _state()

    for method, url, body, *_ in _writes(*mine):
        assert client.open(url, method=method, json=body, headers=_key_header(key)).status_code == 401, url

    assert _state() == before


def test_a_deactivated_owners_write_key_writes_nothing(client, auth_headers, mine):
    key = _new_key(client, auth_headers)
    User.query.filter_by(username="testuser").first().is_active = False
    db.session.commit()
    before = _state()

    for method, url, body, *_ in _writes(*mine):
        assert client.open(url, method=method, json=body, headers=_key_header(key)).status_code == 403, url

    assert _state() == before


def test_a_write_key_is_bounded_by_its_owners_team(client, auth_headers, theirs):
    key = _new_key(client, auth_headers)
    before = _state()

    statuses = [
        client.open(url, method=method, json=body, headers=_key_header(key)).status_code
        for method, url, body, *_ in _writes(*theirs)
    ]

    assert statuses == [403, 404, 404, 404]
    assert _state() == before


def test_with_both_a_jwt_and_a_key_the_key_decides(client, auth_headers, admin_headers, theirs):
    """An admin's JWT next to a developer's key does not lend the key the admin's reach."""
    key = _new_key(client, auth_headers)
    before = _state()

    for method, url, body, *_ in _writes(*theirs):
        r = client.open(url, method=method, json=body, headers={**admin_headers, **_key_header(key)})
        assert r.status_code in (403, 404), url

    assert _state() == before


@pytest.mark.parametrize(
    "extra, expected",
    [({"X-Api-Key": "ndk_not-a-real-key"}, 401), ({"Authorization": "Bearer not-a-token"}, 422)],
    ids=["bad key, good token", "good key, bad token"],
)
def test_with_both_neither_bad_credential_is_covered_by_the_other(client, auth_headers, mine, extra, expected):
    headers = {**auth_headers, **_key_header(_new_key(client, auth_headers)), **extra}
    before = _state()

    for method, url, body, *_ in _writes(*mine):
        assert client.open(url, method=method, json=body, headers=headers).status_code == expected, url

    assert _state() == before


@pytest.mark.parametrize("scope", ["read", "write"])
def test_a_key_cannot_make_a_key(client, auth_headers, scope):
    key = _new_key(client, auth_headers, scope=scope)

    r = client.post("/api/v1/api-keys", headers=_key_header(key), json={"name": "stronger", "scope": "write"})

    assert r.status_code == 401
    assert ApiKey.query.count() == 1


def test_a_request_with_no_credential_answers_as_it_did_before(client, mine):
    r = client.post("/api/v1/tasks", json={"title": "x", "project_id": mine[0]})

    assert r.status_code == 401
    assert r.json["msg"] == "Missing Authorization Header"


def test_an_idempotent_create_replays_for_a_key_only_while_it_lives(client, auth_headers, mine):
    key = _new_key(client, auth_headers)
    user_id = User.query.filter_by(username="testuser").first().id
    extensions.redis_client.delete(f"idempotency:{user_id}:POST /tasks:key-retry")
    headers = {**_key_header(key), "Idempotency-Key": "key-retry"}
    body = {"title": "Only once", "project_id": mine[0]}

    first = client.post("/api/v1/tasks", json=body, headers=headers)
    second = client.post("/api/v1/tasks", json=body, headers=headers)
    _revoke(client, auth_headers, key["id"])
    third = client.post("/api/v1/tasks", json=body, headers=headers)
    extensions.redis_client.delete(f"idempotency:{user_id}:POST /tasks:key-retry")

    assert (first.status_code, second.status_code, third.status_code) == (201, 201, 401)
    assert first.json == second.json
    assert Task.query.filter_by(title="Only once").count() == 1


@pytest.fixture
def limited(monkeypatch):
    """Rate limiting on: 2 per hour per address when anonymous, 4 per hour per user. Yields (client, keys, jwt)."""
    monkeypatch.setattr(TestingConfig, "RATELIMIT_ENABLED", True)
    monkeypatch.setattr(TestingConfig, "RATELIMIT_STORAGE_URI", "memory://")
    monkeypatch.setenv("RATELIMIT_DEFAULT", "2 per hour")
    monkeypatch.setenv("RATELIMIT_PER_USER", "4 per hour")
    app = create_app("testing")
    limiter.reset()  # module-level: counters from an earlier test would carry over
    with app.app_context():
        db.create_all()
        team = Team(name="T")
        db.session.add(team)
        db.session.commit()
        user = User(email="k@x.com", username="keyed", full_name="k", team_id=team.id)
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
        keys = []
        for name in ("one", "two"):
            plaintext = api_keys.generate_key()
            db.session.add(
                ApiKey(
                    user_id=user.id,
                    name=name,
                    scope="write",
                    key_hash=api_keys.hash_key(plaintext),
                    created_at=utcnow(),
                )
            )
            keys.append({"X-Api-Key": plaintext})
        db.session.commit()
        token = create_access_token(identity=str(user.id), additional_claims={"tv": 0})
        try:
            yield app.test_client(), keys, {"Authorization": f"Bearer {token}"}
        finally:
            db.session.remove()
            db.drop_all()
            db.engine.dispose()


def _post_task(client, headers):
    """An empty body: 400 once authenticated, so nothing is written and only the limiter varies."""
    return client.post("/api/v1/tasks", headers=headers, json={}).status_code


def test_a_key_is_counted_against_its_owners_budget(limited):
    client, (first, second), jwt = limited

    codes = [_post_task(client, h) for h in (first, first, second, jwt, first)]

    assert codes == [400, 400, 400, 400, 429]  # one budget for the user, whichever key or token


def test_a_made_up_key_is_counted_against_the_address(limited):
    client, (first, _), _jwt = limited

    codes = [_post_task(client, {"X-Api-Key": f"ndk_made-up-{n}"}) for n in range(3)]

    assert codes == [401, 401, 429]
    assert _post_task(client, first) == 400  # the owner's budget is untouched


def test_a_revoked_key_is_counted_against_the_address(limited):
    client, (first, _), _jwt = limited
    for key in ApiKey.query.all():
        key.revoked_at = utcnow()
    db.session.commit()

    assert [_post_task(client, first) for _ in range(3)] == [401, 401, 429]


def test_a_key_buys_nothing_on_a_route_that_does_not_take_keys(limited):
    client, (first, _), _jwt = limited

    codes = [client.get("/api/v1/teams", headers=first).status_code for _ in range(3)]

    assert codes == [401, 401, 429]


def test_the_spec_shows_which_routes_take_a_key(app, client):
    spec = client.get("/apispec_1.json").get_json()

    listed = {
        (method.upper(), path)
        for path, operations in spec["paths"].items()
        for method, operation in operations.items()
        if any("ApiKeyAuth" in entry for entry in operation.get("security", []))
    }

    def spec_path(rule):
        return re.sub(r"<(?:[^:<>]+:)?([^<>]+)>", r"{\1}", rule)

    assert listed == {(method, spec_path(rule)) for method, rule in READ_ROUTES | WRITE_ROUTES}
    assert spec["securityDefinitions"]["ApiKeyAuth"]["name"] == "X-Api-Key"
