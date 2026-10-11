"""G4: a project's activity feed from audit_logs — its own creation, its tasks' events, and
those tasks' comments and attachments, team-scoped."""

import pytest

from src.extensions import db
from src.models.attachment import Attachment
from src.models.audit_log import AuditLog
from src.models.comment import Comment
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
        other_task = Task(title="T2", project_id=other_project.id, creator_id=dev.id)
        db.session.add_all([task, other_task])
        db.session.commit()

        comment = Comment(content="c", task_id=task.id, author_id=dev.id)
        other_comment = Comment(content="c2", task_id=other_task.id, author_id=dev.id)
        db.session.add_all([comment, other_comment])
        db.session.commit()

        attachment = Attachment(filename="f.pdf", storage_key="k", task_id=task.id, uploaded_by=dev.id)
        db.session.add(attachment)
        db.session.commit()

        db.session.add_all(
            [
                AuditLog(user_id=dev.id, action="created", entity_type="project", entity_id=project.id),
                AuditLog(user_id=dev.id, action="created", entity_type="task", entity_id=task.id),
                AuditLog(user_id=dev.id, action="created", entity_type="comment", entity_id=comment.id),
                AuditLog(user_id=dev.id, action="created", entity_type="attachment", entity_id=attachment.id),
                AuditLog(user_id=dev.id, action="created", entity_type="project", entity_id=other_project.id),
                AuditLog(user_id=dev.id, action="created", entity_type="comment", entity_id=other_comment.id),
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
    assert r.json["total"] == 4  # project, task, comment, attachment -- not the unrelated user event
    entity_types = {e["entity_type"] for e in entries}
    assert entity_types == {"project", "task", "comment", "attachment"}
    project_entries = [e for e in entries if e["entity_type"] == "project"]
    assert [e["entity_id"] for e in project_entries] == [world["ids"]["project_id"]]  # not the other project's


def test_feed_excludes_another_projects_task_comment(client, world):
    """The other project's task has its own comment audit row, planted specifically to prove
    the comment/attachment filter is scoped by this project's own tasks, not global."""
    r = client.get(f"/api/v1/projects/{world['ids']['project_id']}/activity", headers=world["dev"])

    comment_entries = [e for e in r.json["activity"] if e["entity_type"] == "comment"]
    assert len(comment_entries) == 1


def test_another_teams_developer_is_refused(client, world):
    r = client.get(f"/api/v1/projects/{world['ids']['project_id']}/activity", headers=world["dev_b"])
    assert r.status_code == 404


def test_unknown_project_is_404(client, world):
    r = client.get("/api/v1/projects/999999/activity", headers=world["dev"])
    assert r.status_code == 404


def test_newest_first(app, client, world):
    with app.app_context():
        db.session.add(AuditLog(action="updated", entity_type="project", entity_id=world["ids"]["project_id"]))
        db.session.commit()

    r = client.get(f"/api/v1/projects/{world['ids']['project_id']}/activity", headers=world["dev"])

    actions = [e["action"] for e in r.json["activity"]]
    assert actions[0] == "updated"  # the most recently added row comes first


def test_feed_entries_carry_no_client_address_and_no_user_agent(app, client, world):
    """Finding 250: the audit row stores them; the feed any team member reads must not return them."""
    with app.app_context():
        db.session.add(
            AuditLog(
                action="updated",
                entity_type="project",
                entity_id=world["ids"]["project_id"],
                ip_address="203.0.113.77",
                user_agent="PrivateBrowser/9.9",
            )
        )
        db.session.commit()

    r = client.get(f"/api/v1/projects/{world['ids']['project_id']}/activity", headers=world["dev"])

    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert "203.0.113.77" not in body and "PrivateBrowser" not in body
    for entry in r.json["activity"]:
        assert set(entry) == {"id", "user", "action", "entity_type", "entity_id", "changes", "created_at"}
