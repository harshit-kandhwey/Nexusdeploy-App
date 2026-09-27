"""G6: GET /search and GET /tasks/export accept a "read"-scope X-Api-Key instead of a JWT."""

import pytest

from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.user import User


@pytest.fixture
def project_id(client, auth_headers):
    with client.application.app_context():
        user = User.query.filter_by(username="testuser").first()
        project = Project(name="Rocket Launch", team_id=user.team_id)
        db.session.add(project)
        db.session.commit()
        db.session.add(Task(title="Fix telemetry", project_id=project.id, creator_id=user.id))
        db.session.commit()
        return project.id


@pytest.fixture
def api_key(client, auth_headers):
    r = client.post("/api/v1/api-keys", headers=auth_headers, json={"name": "ci"})
    return r.json["key"]


def test_search_with_a_valid_api_key_succeeds(client, project_id, api_key):
    r = client.get("/api/v1/search?q=rocket", headers={"X-Api-Key": api_key})
    assert r.status_code == 200 and [p["name"] for p in r.json["projects"]] == ["Rocket Launch"]


def test_search_with_no_key_and_no_jwt_is_401(client, project_id):
    r = client.get("/api/v1/search?q=rocket")
    assert r.status_code == 401


def test_search_with_an_unknown_key_is_401(client, project_id):
    r = client.get("/api/v1/search?q=rocket", headers={"X-Api-Key": "ndk_not-a-real-key"})
    assert r.status_code == 401


def test_search_with_a_revoked_key_is_401(client, project_id, api_key, auth_headers):
    key_id = client.get("/api/v1/api-keys", headers=auth_headers).json["api_keys"][0]["id"]
    client.delete(f"/api/v1/api-keys/{key_id}", headers=auth_headers)

    r = client.get("/api/v1/search?q=rocket", headers={"X-Api-Key": api_key})
    assert r.status_code == 401


def test_search_still_accepts_a_normal_jwt(client, auth_headers, project_id):
    r = client.get("/api/v1/search?q=rocket", headers=auth_headers)
    assert r.status_code == 200


def test_search_with_a_garbage_jwt_and_no_key_is_still_refused(client, project_id):
    r = client.get("/api/v1/search?q=rocket", headers={"Authorization": "Bearer not-a-token"})
    assert r.status_code in (401, 422)


def test_export_with_a_valid_api_key_succeeds(client, project_id, api_key):
    r = client.get("/api/v1/tasks/export?format=json", headers={"X-Api-Key": api_key})
    assert r.status_code == 200


def test_import_does_not_accept_an_api_key(client, project_id, api_key):
    """Only the read-only export route accepts a key; import (a write) stays JWT-only."""
    r = client.post("/api/v1/tasks/import", headers={"X-Api-Key": api_key}, data={}, content_type="multipart/form-data")
    assert r.status_code == 401


def test_the_api_key_authenticates_as_its_owner_not_as_a_generic_caller(client, project_id, api_key):
    """The key belongs to auth_headers' user; the response is scoped to that user's team,
    same as if they had used their own JWT."""
    r = client.get("/api/v1/search?q=rocket", headers={"X-Api-Key": api_key})
    assert r.json["projects"][0]["name"] == "Rocket Launch"
