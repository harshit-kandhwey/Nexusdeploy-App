"""G4: time tracking — log minutes against a task, list a task's entries and their total."""

import pytest

from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User


@pytest.fixture
def world(app, client):
    with app.app_context():
        team, other_team = Team(name="Alpha"), Team(name="Beta")
        db.session.add_all([team, other_team])
        db.session.commit()

        dev = User(email="dev@x.com", username="dev", full_name="Dev", role="developer", team_id=team.id)
        dev.set_password("password123")
        other = User(email="other@x.com", username="other", full_name="Other", role="developer", team_id=other_team.id)
        other.set_password("password123")
        db.session.add_all([dev, other])
        db.session.commit()

        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="T", project_id=project.id, creator_id=dev.id)
        db.session.add(task)
        db.session.commit()

        ids = {"task_id": task.id}

    def login(username):
        r = client.post("/api/v1/auth/login", json={"username": username, "password": "password123"})
        return {"Authorization": f"Bearer {r.json['access_token']}"}

    return {"dev": login("dev"), "other": login("other"), "ids": ids}


def test_no_time_entries_at_first(client, world):
    r = client.get(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"])
    assert r.status_code == 200
    assert r.json == {"time_entries": [], "total_minutes": 0}


def test_logging_time(client, world):
    r = client.post(
        f"/api/v1/tasks/{world['ids']['task_id']}/time-entries",
        headers=world["dev"],
        json={"minutes": 90, "note": "Investigated the bug"},
    )
    assert r.status_code == 201
    assert r.json["minutes"] == 90
    assert r.json["note"] == "Investigated the bug"
    assert r.json["user"]["username"] == "dev"

    listed = client.get(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"])
    assert listed.json["total_minutes"] == 90
    assert len(listed.json["time_entries"]) == 1


def test_logging_time_without_a_note(client, world):
    r = client.post(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": 30})
    assert r.status_code == 201
    assert r.json["note"] is None


def test_several_entries_accumulate(client, world):
    client.post(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": 30})
    client.post(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": 45})

    r = client.get(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"])
    assert r.json["total_minutes"] == 75
    assert len(r.json["time_entries"]) == 2

    task = client.get(f"/api/v1/tasks/{world['ids']['task_id']}", headers=world["dev"])
    assert task.json["total_minutes"] == 75


def test_minutes_must_be_at_least_one(client, world):
    r = client.post(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": 0})
    assert r.status_code == 400


def test_minutes_cannot_be_negative(client, world):
    r = client.post(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": -5})
    assert r.status_code == 400


def test_minutes_cannot_exceed_the_cap(client, world):
    r = client.post(
        f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": 1441}
    )
    assert r.status_code == 400


def test_minutes_at_the_cap_is_accepted(client, world):
    r = client.post(
        f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={"minutes": 1440}
    )
    assert r.status_code == 201


def test_minutes_is_required(client, world):
    r = client.post(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["dev"], json={})
    assert r.status_code == 400


def test_another_teams_developer_is_refused(client, world):
    r = client.post(
        f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["other"], json={"minutes": 30}
    )
    assert r.status_code == 403

    listed = client.get(f"/api/v1/tasks/{world['ids']['task_id']}/time-entries", headers=world["other"])
    assert listed.status_code == 403


def test_unknown_task_is_404(client, world):
    r = client.post("/api/v1/tasks/999999/time-entries", headers=world["dev"], json={"minutes": 30})
    assert r.status_code == 404
