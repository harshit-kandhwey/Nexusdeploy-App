"""SA-21: another person's account nested in a task, a time entry or a watcher list shows who they are, nothing more."""

import pytest

from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User

PUBLIC_KEYS = {"id", "username", "full_name"}


@pytest.fixture
def world(app, client):
    with app.app_context():
        team = Team(name="Alpha")
        db.session.add(team)
        db.session.commit()

        creator = User(email="c@x.com", username="creator", full_name="Creator", role="manager", team_id=team.id)
        assignee = User(
            email="a@x.com",
            username="assignee",
            full_name="Assignee",
            role="developer",
            team_id=team.id,
            notify_email_on_comment=False,
        )
        for user in (creator, assignee):
            user.set_password("password123")
        db.session.add_all([creator, assignee])
        db.session.commit()

        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="T", project_id=project.id, creator_id=creator.id, assignee_id=assignee.id)
        db.session.add(task)
        db.session.commit()
        task_id = task.id

    def login(username):
        r = client.post("/api/v1/auth/login", json={"username": username, "password": "password123"})
        return {"Authorization": f"Bearer {r.json['access_token']}"}

    return {"creator": login("creator"), "assignee": login("assignee"), "task_id": task_id}


def test_a_task_shows_its_creator_and_assignee_by_name_only(client, world):
    r = client.get(f"/api/v1/tasks/{world['task_id']}", headers=world["assignee"])

    assert r.status_code == 200
    assert set(r.json["creator"]) == PUBLIC_KEYS and r.json["creator"]["username"] == "creator"
    assert set(r.json["assignee"]) == PUBLIC_KEYS and r.json["assignee"]["username"] == "assignee"


def test_a_task_list_shows_its_creator_and_assignee_by_name_only(client, world):
    r = client.get("/api/v1/tasks", headers=world["assignee"])

    assert r.status_code == 200 and r.json["tasks"]
    task = r.json["tasks"][0]
    assert set(task["creator"]) == PUBLIC_KEYS and set(task["assignee"]) == PUBLIC_KEYS


def test_a_time_entry_shows_its_user_by_name_only(client, world):
    created = client.post(
        f"/api/v1/tasks/{world['task_id']}/time-entries", headers=world["assignee"], json={"minutes": 5}
    )
    listed = client.get(f"/api/v1/tasks/{world['task_id']}/time-entries", headers=world["creator"])

    assert created.status_code == 201 and set(created.json["user"]) == PUBLIC_KEYS
    assert listed.status_code == 200 and set(listed.json["time_entries"][0]["user"]) == PUBLIC_KEYS


def test_a_watcher_list_shows_each_watcher_by_name_only(client, world):
    assert client.post(f"/api/v1/tasks/{world['task_id']}/watch", headers=world["assignee"]).status_code == 200

    r = client.get(f"/api/v1/tasks/{world['task_id']}/watchers", headers=world["creator"])

    assert r.status_code == 200 and len(r.json["watchers"]) == 1
    assert set(r.json["watchers"][0]) == PUBLIC_KEYS and r.json["watchers"][0]["username"] == "assignee"


def test_the_users_own_record_still_carries_the_full_profile(client, world):
    """to_dict() stays for the profile endpoints: only the copies nested for other people are reduced."""
    r = client.get(f"/api/v1/users/{_id_of(client, world['assignee'])}", headers=world["assignee"])

    assert r.status_code == 200
    assert {"role", "is_active", "team_id", "email", "notify_email_on_comment"} <= set(r.json)


def _id_of(client, headers):
    task = client.get("/api/v1/tasks", headers=headers).json["tasks"][0]
    return task["assignee"]["id"]
