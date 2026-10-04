"""A user who leaves a team (or is deactivated) must not keep receiving what the team's tasks carry.
Their watches and assignments are removed in the same change, and each unassignment is audited."""

import pytest

from src.extensions import db
from src.models.audit_log import AuditLog
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User


@pytest.fixture
def world(app, client, auth_headers, admin_headers):
    """testuser (in 'Test Team') watches one task and is assigned another; a second team exists."""
    with app.app_context():
        team = Team.query.first()
        member = User.query.filter_by(username="testuser").first()
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        watched = Task(title="Watched", project_id=project.id, creator_id=member.id)
        assigned = Task(title="Assigned", project_id=project.id, creator_id=member.id, assignee_id=member.id)
        db.session.add_all([watched, assigned])
        db.session.commit()
        watched.watchers.append(member)
        other_team = Team(name="Other")
        db.session.add(other_team)
        db.session.commit()
        return {
            "member_id": member.id,
            "watched_id": watched.id,
            "assigned_id": assigned.id,
            "other_team_id": other_team.id,
            "admin": admin_headers,
        }


def _state(app, w):
    with app.app_context():
        watched = db.session.get(Task, w["watched_id"])
        assigned = db.session.get(Task, w["assigned_id"])
        return [u.id for u in watched.watchers], assigned.assignee_id


def test_moving_a_user_to_another_team_removes_their_watches_and_assignments(app, client, world):
    r = client.put(
        f"/api/v1/users/{world['member_id']}", headers=world["admin"], json={"team_id": world["other_team_id"]}
    )
    assert r.status_code == 200, r.get_json()

    watchers, assignee = _state(app, world)
    assert watchers == [] and assignee is None


def test_each_unassignment_is_audited(app, client, world):
    client.put(f"/api/v1/users/{world['member_id']}", headers=world["admin"], json={"team_id": world["other_team_id"]})

    with app.app_context():
        row = AuditLog.query.filter_by(entity_type="task", entity_id=world["assigned_id"], action="unassigned").one()
        assert row.changes["assignee_id"] == [world["member_id"], None]


def test_removing_a_user_from_every_team_does_the_same(app, client, world):
    r = client.put(f"/api/v1/users/{world['member_id']}", headers=world["admin"], json={"team_id": None})
    assert r.status_code == 200

    watchers, assignee = _state(app, world)
    assert watchers == [] and assignee is None


def test_deactivating_a_user_removes_their_watches_and_assignments(app, client, world):
    r = client.put(f"/api/v1/users/{world['member_id']}", headers=world["admin"], json={"is_active": False})
    assert r.status_code == 200

    watchers, assignee = _state(app, world)
    assert watchers == [] and assignee is None


def test_the_delete_route_does_the_same(app, client, world):
    r = client.delete(f"/api/v1/users/{world['member_id']}", headers=world["admin"])
    assert r.status_code == 200

    watchers, assignee = _state(app, world)
    assert watchers == [] and assignee is None


def test_an_update_that_keeps_the_same_team_changes_nothing(app, client, world):
    with app.app_context():
        same_team = User.query.filter_by(username="testuser").first().team_id
    r = client.put(f"/api/v1/users/{world['member_id']}", headers=world["admin"], json={"team_id": same_team})
    assert r.status_code == 200

    watchers, assignee = _state(app, world)
    assert watchers == [world["member_id"]] and assignee == world["member_id"]
