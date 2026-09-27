"""G6: ETag on GET /tasks/{id} and GET /projects/{id}, If-Match on their PUT — optimistic
concurrency, so a client's update cannot silently clobber a change it never saw."""

import pytest

from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.user import User


@pytest.fixture
def project_id(client, auth_headers):
    with client.application.app_context():
        user = User.query.filter_by(username="testuser").first()
        project = Project(name="Test Project", team_id=user.team_id)
        db.session.add(project)
        db.session.commit()
        return project.id


@pytest.fixture
def task_id(client, auth_headers, project_id):
    r = client.post("/api/v1/tasks", headers=auth_headers, json={"title": "T", "project_id": project_id})
    assert r.status_code == 201
    return r.json["id"]


def test_get_task_returns_an_etag(client, auth_headers, task_id):
    r = client.get(f"/api/v1/tasks/{task_id}", headers=auth_headers)
    assert r.status_code == 200 and r.headers.get("ETag", "").startswith('W/"')


def test_put_with_no_if_match_always_succeeds(client, auth_headers, task_id):
    r = client.put(f"/api/v1/tasks/{task_id}", json={"title": "Renamed"}, headers=auth_headers)
    assert r.status_code == 200


def test_put_with_the_current_etag_succeeds(client, auth_headers, task_id):
    etag = client.get(f"/api/v1/tasks/{task_id}", headers=auth_headers).headers["ETag"]
    r = client.put(
        f"/api/v1/tasks/{task_id}", json={"title": "Renamed"}, headers={**auth_headers, "If-Match": etag}
    )
    assert r.status_code == 200


def test_put_with_a_stale_etag_is_412(client, auth_headers, task_id):
    stale_etag = client.get(f"/api/v1/tasks/{task_id}", headers=auth_headers).headers["ETag"]

    # Someone else's update changes updated_at, making the etag above stale.
    client.put(f"/api/v1/tasks/{task_id}", json={"title": "Changed by someone else"}, headers=auth_headers)

    r = client.put(
        f"/api/v1/tasks/{task_id}",
        json={"title": "My conflicting change"},
        headers={**auth_headers, "If-Match": stale_etag},
    )
    assert r.status_code == 412

    with client.application.app_context():
        assert db.session.get(Task, task_id).title == "Changed by someone else"  # not clobbered


def test_get_project_returns_an_etag_and_put_honours_if_match(client, manager_headers, project_id):
    etag = client.get(f"/api/v1/projects/{project_id}", headers=manager_headers).headers["ETag"]
    ok = client.put(
        f"/api/v1/projects/{project_id}", json={"name": "Renamed"}, headers={**manager_headers, "If-Match": etag}
    )
    assert ok.status_code == 200

    conflict = client.put(
        f"/api/v1/projects/{project_id}",
        json={"name": "Conflict"},
        headers={**manager_headers, "If-Match": etag},  # the same, now-stale etag reused
    )
    assert conflict.status_code == 412
