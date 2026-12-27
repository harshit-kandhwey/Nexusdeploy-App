"""ETag on GET /teams/{id} and GET /users/{id}, optional If-Match on their PUT."""

import os
import threading
import time
from unittest.mock import patch

import pytest
from sqlalchemy import event

from src.api.v1 import teams as teams_module
from src.api.v1 import users as users_module
from src.extensions import db
from src.models.team import Team
from src.models.user import User

needs_postgres = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"), reason="row locks need PostgreSQL"
)

STALE = '"0000000000000000"'


def _id(app, username):
    with app.app_context():
        return User.query.filter_by(username=username).first().id


def _team_id(app, name="Test Team"):
    with app.app_context():
        return Team.query.filter_by(name=name).first().id


def _new_team(app, name):
    with app.app_context():
        team = Team(name=name)
        db.session.add(team)
        db.session.commit()
        return team.id


@pytest.fixture(params=["teams", "users"])
def resource(request, app, admin_headers):
    """(url, a field PUT may change) for a team and for a user."""
    if request.param == "teams":
        return f"/api/v1/teams/{_team_id(app)}", "description"
    return f"/api/v1/users/{_id(app, 'testuser')}", "full_name"


def test_get_returns_a_strong_etag(client, admin_headers, resource):
    url, _ = resource
    r = client.get(url, headers=admin_headers)
    assert r.status_code == 200 and r.headers.get("ETag", "").startswith('"')


@pytest.mark.parametrize("if_match", [None, "*", "current"])
def test_put_succeeds_without_if_match_or_with_one_that_holds(client, admin_headers, resource, if_match):
    url, field = resource
    headers = dict(admin_headers)
    if if_match:
        headers["If-Match"] = client.get(url, headers=admin_headers).headers["ETag"] if if_match != "*" else "*"
    r = client.put(url, headers=headers, json={field: "changed"})
    assert r.status_code == 200 and r.json[field] == "changed"


def test_put_with_a_stale_etag_is_412_and_changes_nothing(client, admin_headers, resource):
    url, field = resource
    stale = client.get(url, headers=admin_headers).headers["ETag"]
    client.put(url, headers=admin_headers, json={field: "theirs"})

    r = client.put(url, headers={**admin_headers, "If-Match": stale}, json={field: "mine"})
    assert r.status_code == 412 and "error" in r.json
    assert client.get(url, headers=admin_headers).json[field] == "theirs"


def test_put_answers_with_the_etag_the_next_get_gives(client, admin_headers, resource):
    url, field = resource
    put = client.put(url, headers=admin_headers, json={field: "changed"})
    assert put.headers["ETag"] == client.get(url, headers=admin_headers).headers["ETag"]
    again = client.put(url, headers={**admin_headers, "If-Match": put.headers["ETag"]}, json={field: "again"})
    assert again.status_code == 200 and again.headers["ETag"] != put.headers["ETag"]


@pytest.mark.parametrize("change", ["member", "project"])
def test_the_team_etag_moves_when_a_counted_field_changes(app, client, admin_headers, change):
    team_id = _team_id(app)
    url = f"/api/v1/teams/{team_id}"
    before = client.get(url, headers=admin_headers)

    if change == "member":
        moved = client.put(
            f"/api/v1/users/{_id(app, 'testuser')}", headers=admin_headers, json={"team_id": None}
        ).status_code
        assert moved == 200
    else:
        made = client.post("/api/v1/projects", headers=admin_headers, json={"name": "P", "team_id": team_id})
        assert made.status_code == 201

    after = client.get(url, headers=admin_headers)
    assert after.json != before.json and after.headers["ETag"] != before.headers["ETag"]
    r = client.put(url, headers={**admin_headers, "If-Match": before.headers["ETag"]}, json={"description": "x"})
    assert r.status_code == 412


def test_someone_who_may_not_edit_a_user_gets_403_not_412_and_takes_no_lock(app, client, auth_headers, admin_headers):
    with patch.object(users_module, "_lock_for_precondition") as lock:
        for user_id in (_id(app, "adminuser"), 999999):
            r = client.put(
                f"/api/v1/users/{user_id}", headers={**auth_headers, "If-Match": STALE}, json={"full_name": "x"}
            )
            assert r.status_code == 403
    lock.assert_not_called()


def test_a_non_admin_gets_403_not_412_on_a_team(app, client, auth_headers):
    for team_id in (_team_id(app), 999999):
        r = client.put(f"/api/v1/teams/{team_id}", headers={**auth_headers, "If-Match": STALE}, json={})
        assert r.status_code == 403


def test_another_teams_record_is_404_with_no_etag(app, client, auth_headers):
    other = _new_team(app, "Other")
    r = client.get(f"/api/v1/teams/{other}", headers=auth_headers)
    assert r.status_code == 404 and "ETag" not in r.headers


def test_a_demotion_locks_the_admins_before_it_writes_the_target(app, client, admin_headers):
    """Writing the target first and then locking the admins in id order can deadlock with a request doing the same."""
    with app.app_context():
        second = User(email="b@test.com", username="second", role="admin", team_id=_team_id(app))
        second.set_password("password123")
        db.session.add(second)
        db.session.commit()
        second_id = second.id
        engine = db.engine

    statements = []

    def record(conn, cursor, statement, *args):
        statements.append(" ".join(statement.split()))

    event.listen(engine, "before_cursor_execute", record)
    try:
        r = client.put(
            f"/api/v1/users/{second_id}", headers=admin_headers, json={"full_name": "B", "role": "developer"}
        )
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert r.status_code == 200
    lock = next(i for i, s in enumerate(statements) if s.startswith("SELECT users.id") and "ORDER BY users.id" in s)
    write = next(i for i, s in enumerate(statements) if s.startswith("UPDATE users"))
    assert lock < write, statements


def _race(app, requests, module, delay=0.6, stagger=0.0):
    """
    Send the requests (url, headers, body) together, holding each open just after its If-Match check, and return
    their (status, body) in order.
    """
    real_check = module.if_match_mismatch

    def slow_check(*args, **kwargs):
        result = real_check(*args, **kwargs)
        time.sleep(delay)
        return result

    results = [None] * len(requests)
    start = threading.Barrier(len(requests))

    def put(index, url, headers, body):
        with app.test_client() as own_client:
            start.wait()
            time.sleep(stagger * index)
            response = own_client.put(url, headers=headers, json=body)
            results[index] = (response.status_code, response.get_json())

    with patch.object(module, "if_match_mismatch", slow_check):
        threads = [threading.Thread(target=put, args=(i, *request)) for i, request in enumerate(requests)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
    return results


@needs_postgres
def test_two_concurrent_puts_with_the_same_etag_one_wins(app, client, admin_headers, resource):
    url, field = resource
    etag = client.get(url, headers=admin_headers).headers["ETag"]
    module = teams_module if "/teams/" in url else users_module
    headers = {**admin_headers, "If-Match": etag}

    results = _race(app, [(url, headers, {field: "first"}), (url, headers, {field: "second"})], module)

    assert sorted(status for status, _ in results) == [200, 412], results


@pytest.fixture
def two_admins(app, client, admin_headers):
    """(id, headers) of two admins."""
    with app.app_context():
        second = User(email="b@test.com", username="second", role="admin", team_id=_team_id(app))
        second.set_password("password123")
        db.session.add(second)
        db.session.commit()
    login = client.post("/api/v1/auth/login", json={"username": "second", "password": "password123"})
    second_headers = {"Authorization": f'Bearer {login.json["access_token"]}'}
    return (_id(app, "adminuser"), admin_headers), (_id(app, "second"), second_headers)


@needs_postgres
def test_admins_demoting_each_other_with_if_match_do_not_deadlock(app, client, two_admins):
    (first_id, first), (second_id, second) = two_admins
    requests = []
    for target, actor in ((second_id, first), (first_id, second)):
        etag = client.get(f"/api/v1/users/{target}", headers=actor).headers["ETag"]
        requests.append((f"/api/v1/users/{target}", {**actor, "If-Match": etag}, {"role": "developer"}))

    results = _race(app, requests, users_module)

    assert sorted(status for status, _ in results) == [200, 409], results
    assert [body["error"] for status, body in results if status == 409] == ["Cannot remove the last active admin"]


@needs_postgres
def test_a_team_put_does_not_deadlock_with_an_admin_being_moved_into_the_team(app, client, two_admins):
    """
    The demotion locks the admins and then refers to the new team; the team PUT holds the team and then writes an
    audit row referring to its admin.
    """
    (_, first), (second_id, _) = two_admins
    team_id = _new_team(app, "Destination")
    url = f"/api/v1/teams/{team_id}"
    etag = client.get(url, headers=first).headers["ETag"]
    real_lock = users_module._active_admin_ids

    def locked_after_the_team():
        time.sleep(0.3)  # the team PUT, started first, holds its row by now
        return real_lock()

    with patch.object(users_module, "_active_admin_ids", locked_after_the_team):
        results = _race(
            app,
            [
                (url, {**first, "If-Match": etag}, {"description": "x"}),
                (f"/api/v1/users/{second_id}", first, {"role": "developer", "team_id": team_id}),
            ],
            teams_module,
            delay=1.2,
            stagger=0.2,
        )

    assert [status for status, _ in results] == [200, 200], results
