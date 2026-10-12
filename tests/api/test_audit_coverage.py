"""Every mutation writes an audit row. These are the ones that used to write none: team create and
update, time entry create, user profile update and deactivation, and a task's due_date."""

import pytest

from src.extensions import db
from src.models.audit_log import AuditLog
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User


def _rows(app, **filters):
    with app.app_context():
        return [(r.action, r.changes, r.user_id) for r in AuditLog.query.filter_by(**filters).order_by(AuditLog.id)]


@pytest.fixture
def world(app, client, admin_headers):
    with app.app_context():
        team = Team(name="Alpha")
        db.session.add(team)
        db.session.commit()
        dev = User(email="dev@x.com", username="dev", full_name="Dev", role="developer", team_id=team.id)
        dev.set_password("password123")
        db.session.add(dev)
        db.session.commit()
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="T", project_id=project.id, creator_id=dev.id)
        db.session.add(task)
        db.session.commit()
        ids = {"team_id": team.id, "dev_id": dev.id, "task_id": task.id}

    r = client.post("/api/v1/auth/login", json={"username": "dev", "password": "password123"})
    return {"admin": admin_headers, "dev": {"Authorization": f"Bearer {r.json['access_token']}"}, **ids}


def test_creating_a_team_is_audited(app, client, world):
    r = client.post("/api/v1/teams", headers=world["admin"], json={"name": "Gamma"})
    assert r.status_code == 201

    with app.app_context():
        admin_id = User.query.filter_by(username="adminuser").one().id
    assert _rows(app, entity_type="team", entity_id=r.json["id"]) == [("created", {"name": "Gamma"}, admin_id)]


def test_a_duplicate_team_name_writes_no_audit_row(app, client, world):
    assert client.post("/api/v1/teams", headers=world["admin"], json={"name": "Alpha"}).status_code == 409
    with app.app_context():
        assert AuditLog.query.filter_by(entity_type="team").count() == 0


def test_updating_a_team_records_what_changed(app, client, world):
    url = f"/api/v1/teams/{world['team_id']}"
    r = client.put(url, headers=world["admin"], json={"name": "Renamed", "status": "active"})
    assert r.status_code == 200

    rows = _rows(app, entity_type="team", entity_id=world["team_id"])
    assert len(rows) == 1 and rows[0][0] == "updated"
    assert rows[0][1]["name"] == {"old": "Alpha", "new": "Renamed"}


def test_a_team_update_that_changes_nothing_writes_no_row(app, client, world):
    client.put(f"/api/v1/teams/{world['team_id']}", headers=world["admin"], json={"name": "Alpha"})
    assert _rows(app, entity_type="team", entity_id=world["team_id"]) == []


def test_logging_time_is_audited(app, client, world):
    r = client.post(f"/api/v1/tasks/{world['task_id']}/time-entries", headers=world["dev"], json={"minutes": 30})
    assert r.status_code == 201

    rows = _rows(app, entity_type="time_entry", entity_id=r.json["id"])
    assert rows == [("created", {"task_id": world["task_id"], "minutes": 30}, world["dev_id"])]


def test_a_profile_update_records_old_and_new_values(app, client, world):
    body = {"full_name": "New Name", "role": "manager", "team_id": None}
    assert client.put(f"/api/v1/users/{world['dev_id']}", headers=world["admin"], json=body).status_code == 200

    rows = _rows(app, entity_type="user", entity_id=world["dev_id"], action="updated")
    assert len(rows) == 1
    changes = rows[0][1]
    # The name is personal data that erasure removes from the user; the audit row says it changed, not what it was.
    assert changes["full_name"] == {"changed": True}
    assert "Dev" not in str(changes.get("full_name")) and "New Name" not in str(rows)
    assert changes["role"] == {"old": "developer", "new": "manager"}
    assert changes["team_id"] == {"old": world["team_id"], "new": None}


def test_a_profile_update_never_records_the_password(app, client, world):
    body = {"current_password": "password123", "password": "a-brand-new-pass-1", "full_name": "Renamed"}
    assert client.put(f"/api/v1/users/{world['dev_id']}", headers=world["dev"], json=body).status_code == 200

    rows = _rows(app, entity_type="user", entity_id=world["dev_id"], action="updated")
    assert "password" not in str(rows) and "a-brand-new-pass-1" not in str(rows)


def test_an_update_that_changes_nothing_writes_no_row(app, client, world):
    client.put(f"/api/v1/users/{world['dev_id']}", headers=world["dev"], json={"full_name": "Dev"})
    assert _rows(app, entity_type="user", entity_id=world["dev_id"], action="updated") == []


def test_deactivating_a_user_is_audited_once(app, client, world):
    assert client.delete(f"/api/v1/users/{world['dev_id']}", headers=world["admin"]).status_code == 200
    assert client.delete(f"/api/v1/users/{world['dev_id']}", headers=world["admin"]).status_code == 200

    assert [r[0] for r in _rows(app, entity_type="user", entity_id=world["dev_id"])] == ["deactivated"]


def test_changing_a_due_date_is_audited(app, client, world):
    url = f"/api/v1/tasks/{world['task_id']}"
    assert client.put(url, headers=world["admin"], json={"due_date": "2026-12-01T00:00:00+00:00"}).status_code == 200
    assert client.put(url, headers=world["admin"], json={"due_date": None}).status_code == 200

    rows = _rows(app, entity_type="task", entity_id=world["task_id"], action="updated")
    assert rows[0][1]["due_date"] == {"old": None, "new": "2026-12-01T00:00:00+00:00"}
    assert rows[1][1]["due_date"] == {"old": "2026-12-01T00:00:00+00:00", "new": None}


def test_erasing_a_user_removes_the_names_older_audit_rows_still_hold(app, client, world):
    """Rows written before the name stopped being recorded may hold it; erasure scrubs them."""
    from src.extensions import db
    from src.models.audit_log import AuditLog

    with app.app_context():
        db.session.add(
            AuditLog(
                user_id=User.query.filter_by(username="adminuser").one().id,
                action="updated",
                entity_type="user",
                entity_id=world["dev_id"],
                changes={"full_name": {"old": "Old Secret Name", "new": "Newer Secret Name"}, "role": {"old": "a"}},
            )
        )
        db.session.commit()

    assert client.post(f"/api/v1/users/{world['dev_id']}/erase", headers=world["admin"]).status_code == 200

    with app.app_context():
        rows = AuditLog.query.filter_by(entity_type="user", entity_id=world["dev_id"], action="updated").all()
        assert rows and all("Secret Name" not in str(r.changes) for r in rows)
        assert rows[0].changes["full_name"] == {"changed": True} and rows[0].changes["role"] == {"old": "a"}


def test_a_repeat_erase_scrubs_rows_written_after_the_first_one(app, client, world):
    """An account erased before the scrub existed still has its old name in audit rows; erasing again clears them."""
    from src.extensions import db
    from src.models.audit_log import AuditLog

    assert client.post(f"/api/v1/users/{world['dev_id']}/erase", headers=world["admin"]).status_code == 200
    with app.app_context():
        db.session.add(
            AuditLog(
                user_id=User.query.filter_by(username="adminuser").one().id,
                action="updated",
                entity_type="user",
                entity_id=world["dev_id"],
                changes={"full_name": {"old": "Legacy Secret Name", "new": "Other"}},
            )
        )
        db.session.commit()

    again = client.post(f"/api/v1/users/{world['dev_id']}/erase", headers=world["admin"])
    assert again.status_code == 200 and again.json == {"message": "Already erased"}

    with app.app_context():
        rows = AuditLog.query.filter_by(entity_type="user", entity_id=world["dev_id"], action="updated").all()
        assert rows and all("Legacy Secret Name" not in str(r.changes) for r in rows)
