"""G1: search across tasks (title, description) and projects (name), scoped like the list endpoints."""

import pytest

from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User


@pytest.fixture
def world(app, client):
    with app.app_context():
        team_a, team_b = Team(name="Alpha"), Team(name="Beta")
        db.session.add_all([team_a, team_b])
        db.session.commit()

        dev = User(email="dev@x.com", username="dev", full_name="Dev", role="developer", team_id=team_a.id)
        dev.set_password("password123")
        admin = User(email="admin@x.com", username="admin", full_name="Admin", role="admin")
        admin.set_password("password123")
        db.session.add_all([dev, admin])
        db.session.commit()

        project_a = Project(name="Rocket Launch", team_id=team_a.id)
        project_b = Project(name="Rocket Fuel", team_id=team_b.id)
        db.session.add_all([project_a, project_b])
        db.session.commit()

        task_a = Task(title="Fix telemetry glitch", project_id=project_a.id, creator_id=admin.id)
        task_b = Task(title="Fix telemetry sensor", project_id=project_b.id, creator_id=admin.id)
        db.session.add_all([task_a, task_b])
        db.session.commit()

    dev_login = client.post("/api/v1/auth/login", json={"username": "dev", "password": "password123"})
    admin_login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "password123"})
    return {
        "dev": {"Authorization": f"Bearer {dev_login.json['access_token']}"},
        "admin": {"Authorization": f"Bearer {admin_login.json['access_token']}"},
    }


def test_missing_q_is_400(client, world):
    assert client.get("/api/v1/search", headers=world["dev"]).status_code == 400


def test_q_too_short_is_400(client, world):
    assert client.get("/api/v1/search?q=a", headers=world["dev"]).status_code == 400


def test_q_too_long_is_400(client, world):
    r = client.get("/api/v1/search?q=" + "a" * 201, headers=world["dev"])
    assert r.status_code == 400


def test_matches_task_title(client, world):
    r = client.get("/api/v1/search?q=telemetry", headers=world["dev"])

    assert r.status_code == 200
    assert [t["title"] for t in r.json["tasks"]] == ["Fix telemetry glitch"]


def test_matches_project_name(client, world):
    r = client.get("/api/v1/search?q=rocket", headers=world["dev"])

    assert r.status_code == 200
    assert [p["name"] for p in r.json["projects"]] == ["Rocket Launch"]


def test_scoped_to_the_callers_team(client, world):
    r = client.get("/api/v1/search?q=telemetry", headers=world["dev"])

    assert len(r.json["tasks"]) == 1  # not team Beta's matching task too


def test_admin_sees_every_team(client, world):
    r = client.get("/api/v1/search?q=telemetry", headers=world["admin"])

    assert len(r.json["tasks"]) == 2


def test_no_match_returns_empty_lists(client, world):
    r = client.get("/api/v1/search?q=nonexistentxyz", headers=world["dev"])

    assert r.status_code == 200 and r.json == {"tasks": [], "projects": []}
