"""Conflict and failure answers that no test reached: each must be a clean status, never a 500."""

import io
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.exc import IntegrityError

from src.adapters.storage import StorageError
from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User
from src.services import account_tokens


def _integrity_error():
    return IntegrityError("INSERT", {}, Exception("unique"))


def test_a_registration_race_lost_at_commit_is_409(client):
    with client.application.app_context():
        token = account_tokens.make_registration_token("race@example.com", "racer", "")
    with patch.object(db.session, "commit", side_effect=_integrity_error()):
        response = client.post("/api/v1/auth/register/confirm", json={"token": token, "password": "password123"})
    assert response.status_code == 409


def test_a_team_rename_that_loses_the_unique_index_race_is_409(client, admin_headers):
    with client.application.app_context():
        team = Team(name="Original")
        db.session.add(team)
        db.session.commit()
        team_id = team.id
    with patch.object(db.session, "commit", side_effect=_integrity_error()):
        response = client.put(f"/api/v1/teams/{team_id}", headers=admin_headers, json={"name": "Renamed"})
    assert response.status_code == 409


# --- project creation and its idempotency key -----------------------------------------------------------------


@pytest.fixture
def team_id(client, manager_headers):
    with client.application.app_context():
        return User.query.filter_by(username="manageruser").first().team_id


def test_a_rejected_project_create_gives_its_key_back(client, manager_headers, team_id):
    headers = {**manager_headers, "Idempotency-Key": "proj-400"}
    first = client.post("/api/v1/projects", headers=headers, json={"name": "", "team_id": team_id})
    assert first.status_code == 400
    again = client.post("/api/v1/projects", headers=headers, json={"name": "Fixed", "team_id": team_id})
    assert again.status_code == 201  # not 409 "in progress": the failed attempt released the key


def test_a_crashed_project_create_gives_its_key_back(client, manager_headers, team_id):
    headers = {**manager_headers, "Idempotency-Key": "proj-crash"}
    with patch("src.api.v1.projects._create_project", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            client.post("/api/v1/projects", headers=headers, json={"name": "P", "team_id": team_id})
    again = client.post("/api/v1/projects", headers=headers, json={"name": "P", "team_id": team_id})
    assert again.status_code == 201


# --- CSV import -----------------------------------------------------------------------------------------------


def _upload(client, headers, raw):
    return client.post(
        "/api/v1/tasks/import",
        headers=headers,
        data={"file": (io.BytesIO(raw), "t.csv", "text/csv")},
        content_type="multipart/form-data",
    )


def test_an_import_that_is_not_utf8_is_400(client, auth_headers):
    response = _upload(client, auth_headers, b"title,project_id\n\xff\xfe,1\n")
    assert response.status_code == 400
    assert "UTF-8" in response.get_json()["error"]


def test_a_cell_past_the_parser_limit_is_400_without_the_parser_text(client, auth_headers):
    raw = "title,project_id\n" + "x" * 200000 + ",1\n"
    response = _upload(client, auth_headers, raw.encode())
    assert response.status_code == 400
    error = response.get_json()["error"]
    assert "field limit" not in error and "131072 characters" in error


def test_an_import_row_with_an_assignee_on_another_team_or_inactive_is_a_row_error(client, auth_headers):
    with client.application.app_context():
        mine = User.query.filter_by(username="testuser").first()
        other_team = Team(name="Elsewhere")
        db.session.add(other_team)
        db.session.commit()
        outsider = User(email="out@example.com", username="outsider", team_id=other_team.id)
        outsider.set_password("password123")
        inactive = User(email="gone@example.com", username="gone", team_id=mine.team_id, is_active=False)
        inactive.set_password("password123")
        project = Project(name="P", team_id=mine.team_id)
        db.session.add_all([outsider, inactive, project])
        db.session.commit()
        pid, outsider_id, inactive_id = project.id, outsider.id, inactive.id
    raw = f"title,project_id,assignee_id\nA,{pid},{outsider_id}\nB,{pid},{inactive_id}\nC,{pid},\n".encode()
    response = _upload(client, auth_headers, raw).get_json()
    assert response["created_count"] == 1
    assert [e["row"] for e in response["errors"]] == [2, 3]
    assert len({e["error"] for e in response["errors"]}) == 1  # one message for both


# --- attachments ----------------------------------------------------------------------------------------------


def test_a_storage_failure_on_upload_is_502_and_stores_no_row(client, auth_headers):
    with client.application.app_context():
        mine = User.query.filter_by(username="testuser").first()
        project = Project(name="P", team_id=mine.team_id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="t", project_id=project.id, creator_id=mine.id)
        db.session.add(task)
        db.session.commit()
        task_id = task.id
    storage = MagicMock()
    storage.upload.side_effect = StorageError("down")
    with patch("src.api.v1.attachments.get_storage_backend", return_value=storage):
        response = client.post(
            f"/api/v1/tasks/{task_id}/attachments",
            headers=auth_headers,
            data={"file": (io.BytesIO(b"hello"), "n.txt", "text/plain")},
            content_type="multipart/form-data",
        )
    assert response.status_code == 502
    listing = client.get(f"/api/v1/tasks/{task_id}/attachments", headers=auth_headers).get_json()
    assert listing["count"] == 0


def test_the_user_preference_fields_are_each_updated(client, auth_headers):
    me = client.get("/api/v1/auth/me", headers=auth_headers).get_json()
    body = {
        "notify_email_on_due_soon": False,
        "notify_email_on_overdue": False,
        "notify_email_on_mention": False,
    }
    response = client.put(f"/api/v1/users/{me['id']}", headers=auth_headers, json=body)
    assert response.status_code == 200
    for field, value in body.items():
        assert response.get_json()[field] is value
