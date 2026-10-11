"""Names the application writes itself cannot be registered, and a file name cannot carry a line break."""

import base64
import io

import pytest

from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User
from src.utils.validation import ValidationError, validate_email, validate_username

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="
)


@pytest.mark.parametrize("name", ["erased-user-1", "Erased-User-42", "erased-user-007"])
def test_the_erased_placeholder_name_is_reserved(name):
    with pytest.raises(ValidationError):
        validate_username(name)


@pytest.mark.parametrize("name", ["erased-user", "erased-user-x", "erased-users-1", "my-erased-user-1"])
def test_names_near_the_placeholder_are_allowed(name):
    assert validate_username(name) == name.lower()


def test_the_erased_address_domain_is_reserved():
    with pytest.raises(ValidationError):
        validate_email("erased-user-1@erased.invalid")
    assert validate_email("someone@example.org") == "someone@example.org"


def test_a_registration_cannot_take_the_placeholder_name(client):
    response = client.post("/api/v1/auth/register", json={"email": "a@example.com", "username": "erased-user-1"})
    assert response.status_code == 400


def test_erasure_survives_a_legacy_row_holding_the_placeholder(client, admin_headers):
    with client.application.app_context():
        team = Team.query.first() or Team(name="T")
        db.session.add(team)
        db.session.commit()
        squatter = User(email="squat@example.com", username="erased-user-9999", team_id=team.id)
        squatter.set_password("password123")
        victim = User(email="victim@example.com", username="victim", team_id=team.id)
        victim.set_password("password123")
        db.session.add_all([squatter, victim])
        db.session.commit()
        victim_id = victim.id
        # make the placeholder collide: the victim's id gets the squatter's name
        squatter.username = f"erased-user-{victim_id}"
        db.session.commit()
    response = client.post(f"/api/v1/users/{victim_id}/erase", headers=admin_headers)
    assert response.status_code == 409
    with client.application.app_context():
        assert db.session.get(User, victim_id).username == "victim"


def _task(client):
    with client.application.app_context():
        team = Team.query.first()
        project = Project(name="p", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        user = User.query.filter_by(username="testuser").first()
        task = Task(title="t", project_id=project.id, creator_id=user.id)
        db.session.add(task)
        db.session.commit()
        return task.id


def _upload(client, headers, task_id, disposition):
    boundary = "XBX"
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; {disposition}\r\nContent-Type: image/png\r\n\r\n'
    )
    body = head.encode() + PNG + f"\r\n--{boundary}--\r\n".encode()
    return client.post(
        f"/api/v1/tasks/{task_id}/attachments",
        headers=headers,
        data=body,
        content_type=f"multipart/form-data; boundary={boundary}",
    )


@pytest.mark.parametrize("disposition", ["filename*=UTF-8''a%0D%0Ab.png", "filename*=UTF-8''a%09b.png"])
def test_a_file_name_with_a_line_break_or_tab_is_a_400(client, auth_headers, disposition):
    response = _upload(client, auth_headers, _task(client), disposition)
    assert response.status_code == 400
    assert "control characters" in response.get_json()["error"]


def test_an_ordinary_file_name_is_still_accepted(client, auth_headers):
    assert _upload(client, auth_headers, _task(client), 'filename="photo one.png"').status_code == 201


def test_an_oversize_csv_cell_is_a_400_not_a_500(client, auth_headers):
    big = "x" * 200_000
    data = {"file": (io.BytesIO(f"title,project_id\n{big},1\n".encode()), "t.csv", "text/csv")}
    response = client.post("/api/v1/tasks/import", headers=auth_headers, data=data, content_type="multipart/form-data")
    assert response.status_code in (400, 413)
