"""G4: a project's activity feed from audit_logs — its own creation and its tasks' events, team-scoped."""

import pytest

from src.extensions import db
from src.models.audit_log import AuditLog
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
        dev_b = User(email="devb@x.com", username="devb", full_name="DevB", role="developer", team_id=team_b.id)
        dev_b.set_password("password123")
        db.session.add_all([dev, dev_b])
        db.session.commit()

        project = Project(name="Alpha Project", team_id=team_a.id)
        other_project = Project(name="Other Project", team_id=team_a.id)
        db.session.add_all([project, other_project])
        db.session.commit()

        task = Task(title="T1", project_id=project.id, creator_id=dev.id)
        db.session.add(task)
        db.session.commit()

        db.session.add_all(
            [
                AuditLog(user_id=dev.id, action="created", entity_type="project", entity_id=project.id),
                AuditLog(user_id=dev.id, action="created", entity_type="task", entity_id=task.id),
                AuditLog(user_id=dev.id, action="created", entity_type="project", entity_id=other_project.id),
                AuditLog(user_id=dev.id, action="deactivated", entity_type="user", entity_id=dev.id),
            ]
        )
        db.session.commit()

        ids = {"project_id": project.id, "other_project_id": other_project.id}

    def login(username):
        r = client.post("/api/v1/auth/login", json={"username": username, "password": "password123"})
        return {"Authorization": f"Bearer {r.json['access_token']}"}

    return {"dev": login("dev"), "dev_b": login("devb"), "ids": ids}


def test_feed_includes_the_projects_own_and_its_tasks_events_only(client, world):
    r = client.get(f"/api/v1/projects/{world['ids']['project_id']}/activity", headers=world["dev"])

    assert r.status_code == 200
    entries = r.json["activity"]
    assert r.json["total"] == 2
    entity_types = {e["entity_type"] for e in entries}
    assert entity_types == {"project", "task"}  # not the unrelated user event
    project_entries = [e for e in entries if e["entity_type"] == "project"]
    assert [e["entity_id"] for e in project_entries] == [world["ids"]["project_id"]]  # not the other project's


def test_another_teams_developer_is_refused(client, world):
    r = client.get(f"/api/v1/projects/{world['ids']['project_id']}/activity", headers=world["dev_b"])
    assert r.status_code == 403


def test_unknown_project_is_404(client, world):
    r = client.get("/api/v1/projects/999999/activity", headers=world["dev"])
    assert r.status_code == 404


def test_newest_first(app, client, world):
    with app.app_context():
        db.session.add(
            AuditLog(action="updated", entity_type="project", entity_id=world["ids"]["project_id"])
        )
        db.session.commit()

    r = client.get(f"/api/v1/projects/{world['ids']['project_id']}/activity", headers=world["dev"])

    actions = [e["action"] for e in r.json["activity"]]
    assert actions[0] == "updated"  # the most recently added row comes first
