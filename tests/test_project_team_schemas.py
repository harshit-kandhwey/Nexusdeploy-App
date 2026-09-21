"""
D17: project and team bodies are validated by schemas. Same statuses and messages as the hand-written
checks, plus a per-field `errors` map on a 400.
"""

import pytest

from src.extensions import db
from src.models.audit_log import AuditLog
from src.models.project import Project
from src.models.team import Team
from src.models.user import User
from src.utils.validation import DESCRIPTION_MAX, PROJECT_NAME_MAX, TEAM_NAME_MAX


@pytest.fixture
def world(app, client, admin_headers):
    """An admin, a team with a project, another team, and a manager of that other team."""
    with app.app_context():
        team = Team.query.first()
        other = Team(name="Other")
        project = Project(name="Original", description="keep me", team_id=team.id)
        db.session.add_all([other, project])
        db.session.commit()
        outsider = User(email="om@x.com", username="othermgr", full_name="OM", role="manager", team_id=other.id)
        outsider.set_password("password123")
        db.session.add(outsider)
        db.session.commit()
        ids = {"team": team.id, "other": other.id, "project": project.id}
    login = client.post("/api/v1/auth/login", json={"username": "othermgr", "password": "password123"})
    return {**ids, "h": admin_headers, "outsider": {"Authorization": f'Bearer {login.json["access_token"]}'}}


def _project(app, w):
    with app.app_context():
        return db.session.get(Project, w["project"])


def _create_project(client, w, headers=None, **body):
    return client.post(
        "/api/v1/projects", json={"name": "New", "team_id": w["team"], **body}, headers=headers or w["h"]
    )


def _update_project(client, w, headers=None, **body):
    return client.put(f"/api/v1/projects/{w['project']}", json=body, headers=headers or w["h"])


NOT_OBJECT = [[], "text", 5]

# ── project create ───────────────────────────────────────────────────────────


def test_project_create_reports_every_missing_field(client, world):
    r = client.post("/api/v1/projects", json={}, headers=world["h"])

    assert r.status_code == 400 and r.json["error"] == "Missing required fields: name, team_id"
    assert set(r.json["errors"]) == {"name", "team_id"}


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("name", 5, "name must be a string"),
        ("name", "   ", "name must not be empty"),
        ("name", "x" * (PROJECT_NAME_MAX + 1), f"name must be at most {PROJECT_NAME_MAX} characters"),
        ("description", ["a"], "description must be a string"),
        ("description", "x" * (DESCRIPTION_MAX + 1), f"description must be at most {DESCRIPTION_MAX} characters"),
        ("team_id", "abc", "team_id must be an integer"),
        ("team_id", True, "team_id must be an integer"),
        ("team_id", 1.9, "team_id must be an integer"),
    ],
)
def test_project_create_refuses_a_bad_value_and_saves_nothing(app, client, world, field, value, message):
    r = _create_project(client, world, **{field: value})

    assert r.status_code == 400 and r.json == {"error": message, "errors": {field: message}}
    with app.app_context():
        assert Project.query.count() == 1


def test_project_create_refuses_an_unknown_team(client, world):
    assert _create_project(client, world, team_id=99999).json == {"error": "team_id 99999 does not exist"}


def test_project_create_defaults_and_trims(client, world):
    r = _create_project(client, world, name="  Padded  ")

    assert r.status_code == 201 and r.json["name"] == "Padded" and r.json["description"] == ""


def test_project_create_keeps_the_description_as_sent_and_accepts_null(client, world):
    assert _create_project(client, world, description="  as sent ").json["description"] == "  as sent "
    assert _create_project(client, world, description=None).json["description"] is None


def test_project_create_ignores_unknown_fields(client, world):
    r = _create_project(client, world, id=999, status="archived", owner_id=1)

    assert r.status_code == 201 and r.json["id"] != 999 and r.json["status"] == "active"


@pytest.mark.parametrize("body", NOT_OBJECT)
def test_project_create_refuses_a_body_that_is_not_an_object(client, world, body):
    r = client.post("/api/v1/projects", json=body, headers=world["h"])

    assert r.status_code == 400 and r.json == {"error": "Request body must be a JSON object"}


def test_a_manager_cannot_create_a_project_in_another_team(client, world):
    assert _create_project(client, world, headers=world["outsider"]).status_code == 403


# ── project update ───────────────────────────────────────────────────────────


def test_project_update_changes_only_the_fields_sent(app, client, world):
    assert _update_project(client, world, name="Renamed").status_code == 200

    project = _project(app, world)
    assert (project.name, project.description, project.status) == ("Renamed", "keep me", "active")


def test_project_update_with_an_empty_object_changes_nothing_and_writes_no_audit(app, client, world):
    assert _update_project(client, world).status_code == 200

    with app.app_context():
        assert AuditLog.query.filter_by(entity_type="project", action="updated").count() == 0


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("name", "", "name must not be empty"),
        ("name", 3, "name must be a string"),
        ("description", {"a": 1}, "description must be a string"),
        ("status", "paused", "Invalid status. Must be one of: active, archived, on_hold"),
        ("status", None, "Invalid status. Must be one of: active, archived, on_hold"),
    ],
)
def test_project_update_refuses_a_bad_value(client, world, field, value, message):
    r = _update_project(client, world, **{field: value})

    assert r.status_code == 400 and r.json == {"error": message, "errors": {field: message}}


def test_a_bad_field_late_in_the_body_leaves_the_project_untouched(app, client, world):
    assert _update_project(client, world, name="Changed", status="paused").status_code == 400

    project = _project(app, world)
    assert project.name == "Original" and project.status == "active"


def test_project_update_sets_status_and_clears_the_description(app, client, world):
    r = _update_project(client, world, status="archived", description=None)

    assert r.status_code == 200 and r.json["status"] == "archived" and r.json["description"] is None
    assert _project(app, world).status == "archived"


def test_project_update_authorization_comes_before_validation(client, world):
    assert _update_project(client, world, headers=world["outsider"], status="paused").status_code == 403


@pytest.mark.parametrize("body", NOT_OBJECT)
def test_project_update_refuses_a_body_that_is_not_an_object(client, world, body):
    r = client.put(f"/api/v1/projects/{world['project']}", json=body, headers=world["h"])

    assert r.status_code == 400 and r.json == {"error": "Request body must be a JSON object"}


# ── team create ──────────────────────────────────────────────────────────────


def _create_team(client, w, **body):
    return client.post("/api/v1/teams", json={"name": "Fresh", **body}, headers=w["h"])


def test_team_create_requires_a_name(client, world):
    r = client.post("/api/v1/teams", json={}, headers=world["h"])

    assert r.status_code == 400
    assert r.json == {"error": "Missing required fields: name", "errors": {"name": "Missing required field"}}


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("name", 5, "name must be a string"),
        ("name", "  ", "name must not be empty"),
        ("name", "x" * (TEAM_NAME_MAX + 1), f"name must be at most {TEAM_NAME_MAX} characters"),
        ("description", 5, "description must be a string"),
    ],
)
def test_team_create_refuses_a_bad_value_and_saves_nothing(app, client, world, field, value, message):
    r = _create_team(client, world, **{field: value})

    assert r.status_code == 400 and r.json == {"error": message, "errors": {field: message}}
    with app.app_context():
        assert Team.query.count() == 2  # the two from the fixtures


def test_team_create_trims_the_name_and_defaults_the_description(client, world):
    r = _create_team(client, world, name="  Padded  ")

    assert r.status_code == 201 and r.json["name"] == "Padded" and r.json["description"] == ""


def test_team_create_stores_the_description_as_sent(client, world):
    assert _create_team(client, world, description="  as sent ").json["description"] == "  as sent "


def test_team_create_with_a_taken_name_is_a_409_not_a_400(client, world):
    assert _create_team(client, world, name="Other").status_code == 409


def test_team_create_is_admin_only_before_the_body_is_read(client, world):
    r = client.post("/api/v1/teams", json={"name": 5}, headers=world["outsider"])

    assert r.status_code == 403


# ── team update ──────────────────────────────────────────────────────────────


def _update_team(client, w, **body):
    return client.put(f"/api/v1/teams/{w['other']}", json=body, headers=w["h"])


def test_team_update_changes_only_the_fields_sent(app, client, world):
    with app.app_context():
        db.session.get(Team, world["other"]).description = "keep me"
        db.session.commit()

    assert _update_team(client, world, name="Renamed").status_code == 200

    with app.app_context():
        team = db.session.get(Team, world["other"])
        assert (team.name, team.description) == ("Renamed", "keep me")


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("name", "", "name must not be empty"),
        ("name", 4, "name must be a string"),
        ("description", [], "description must be a string"),
    ],
)
def test_team_update_refuses_a_bad_value(client, world, field, value, message):
    r = _update_team(client, world, **{field: value})

    assert r.status_code == 400 and r.json == {"error": message, "errors": {field: message}}


def test_team_update_trims_the_name_and_keeps_the_description_as_sent(client, world):
    r = _update_team(client, world, name="  Padded  ", description="  as sent ")

    assert r.status_code == 200 and r.json["name"] == "Padded" and r.json["description"] == "  as sent "


def test_team_update_refuses_a_name_another_team_has(client, world):
    assert _update_team(client, world, name="Test Team").status_code == 409


def test_team_update_may_keep_its_own_name(client, world):
    assert _update_team(client, world, name="Other").status_code == 200


@pytest.mark.parametrize("body", NOT_OBJECT)
def test_team_update_refuses_a_body_that_is_not_an_object(client, world, body):
    r = client.put(f"/api/v1/teams/{world['other']}", json=body, headers=world["h"])

    assert r.status_code == 400 and r.json == {"error": "Request body must be a JSON object"}
