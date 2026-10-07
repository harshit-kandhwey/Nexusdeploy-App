"""G3: export the caller's visible tasks (CSV/JSON) and import tasks from a CSV with row-level errors."""

import csv
import io
import json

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

        project_a = Project(name="Alpha Project", team_id=team_a.id)
        project_b = Project(name="Beta Project", team_id=team_b.id)
        db.session.add_all([project_a, project_b])
        db.session.commit()

        task_a = Task(title="A task", project_id=project_a.id, creator_id=admin.id)
        task_b = Task(title="B task", project_id=project_b.id, creator_id=admin.id)
        db.session.add_all([task_a, task_b])
        db.session.commit()

        ids = {"project_a": project_a.id, "project_b": project_b.id, "task_a": task_a.id}

    dev_login = client.post("/api/v1/auth/login", json={"username": "dev", "password": "password123"})
    admin_login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "password123"})
    return {
        "dev": {"Authorization": f"Bearer {dev_login.json['access_token']}"},
        "admin": {"Authorization": f"Bearer {admin_login.json['access_token']}"},
        "ids": ids,
    }


# ── export ──────────────────────────────────────────────────────────────────


def test_csv_export_is_scoped_to_the_callers_team(client, world):
    r = client.get("/api/v1/tasks/export", headers=world["dev"])

    assert r.status_code == 200 and r.mimetype == "text/csv"
    rows = list(csv.DictReader(io.StringIO(r.get_data(as_text=True))))
    assert [row["title"] for row in rows] == ["A task"]


def test_admin_export_sees_every_team(client, world):
    r = client.get("/api/v1/tasks/export", headers=world["admin"])

    rows = list(csv.DictReader(io.StringIO(r.get_data(as_text=True))))
    assert {row["title"] for row in rows} == {"A task", "B task"}


def test_json_export_format(client, world):
    r = client.get("/api/v1/tasks/export?format=json", headers=world["dev"])

    assert r.status_code == 200 and r.mimetype == "application/json"
    data = json.loads(r.get_data(as_text=True))
    assert [row["title"] for row in data] == ["A task"]


def test_unknown_format_is_400(client, world):
    r = client.get("/api/v1/tasks/export?format=xml", headers=world["dev"])
    assert r.status_code == 400


# ── import ───────────────────────────────────────────────────────────────────


def _csv_file(rows, fieldnames):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)
    return (io.BytesIO(buffer.getvalue().encode()), "tasks.csv")


def test_missing_file_is_400(client, world):
    r = client.post("/api/v1/tasks/import", headers=world["dev"], data={}, content_type="multipart/form-data")
    assert r.status_code == 400


def test_valid_rows_are_created(app, client, world):
    file_field = _csv_file(
        [{"title": "Imported 1", "project_id": world["ids"]["project_a"]}],
        ["title", "project_id"],
    )
    r = client.post(
        "/api/v1/tasks/import", headers=world["dev"], data={"file": file_field}, content_type="multipart/form-data"
    )

    assert r.status_code == 200
    assert r.json["created_count"] == 1 and r.json["error_count"] == 0

    with app.app_context():
        assert Task.query.filter_by(title="Imported 1").count() == 1


def test_a_row_missing_the_title_is_a_row_level_error_not_a_failed_request(client, world):
    file_field = _csv_file(
        [
            {"title": "", "project_id": world["ids"]["project_a"]},
            {"title": "Good row", "project_id": world["ids"]["project_a"]},
        ],
        ["title", "project_id"],
    )
    r = client.post(
        "/api/v1/tasks/import", headers=world["dev"], data={"file": file_field}, content_type="multipart/form-data"
    )

    assert r.status_code == 200
    assert r.json["created_count"] == 1 and r.json["error_count"] == 1
    assert r.json["errors"][0]["row"] == 2  # header is row 1, first data row is row 2


def test_a_row_for_another_teams_project_is_access_denied(client, world):
    file_field = _csv_file(
        [{"title": "Sneaky", "project_id": world["ids"]["project_b"]}],
        ["title", "project_id"],
    )
    r = client.post(
        "/api/v1/tasks/import", headers=world["dev"], data={"file": file_field}, content_type="multipart/form-data"
    )

    assert r.status_code == 200
    assert r.json["created_count"] == 0 and r.json["error_count"] == 1
    assert r.json["errors"][0]["error"] == "Access denied"


def test_an_unknown_project_id_is_a_row_level_error_for_an_admin(client, world):
    file_field = _csv_file([{"title": "T", "project_id": "999999"}], ["title", "project_id"])
    r = client.post(
        "/api/v1/tasks/import", headers=world["admin"], data={"file": file_field}, content_type="multipart/form-data"
    )

    assert r.status_code == 200
    assert r.json["created_count"] == 0 and "does not exist" in r.json["errors"][0]["error"]


def test_an_unknown_project_id_reads_as_access_denied_for_a_non_admin(client, world):
    """The same row error as another team's project, so a developer cannot probe which ids exist."""
    file_field = _csv_file([{"title": "T", "project_id": "999999"}], ["title", "project_id"])
    r = client.post(
        "/api/v1/tasks/import", headers=world["dev"], data={"file": file_field}, content_type="multipart/form-data"
    )

    assert r.status_code == 200
    assert r.json["created_count"] == 0 and r.json["errors"][0]["error"] == "Access denied"


def test_too_many_rows_is_400(client, world):
    from src.api.v1.task_export import MAX_IMPORT_ROWS

    rows = [{"title": f"T{i}", "project_id": world["ids"]["project_a"]} for i in range(MAX_IMPORT_ROWS + 1)]
    file_field = _csv_file(rows, ["title", "project_id"])
    r = client.post(
        "/api/v1/tasks/import", headers=world["dev"], data={"file": file_field}, content_type="multipart/form-data"
    )

    assert r.status_code == 400


def test_csv_export_neutralises_formula_cells(app, client, world):
    # Regression: a title starting with = was written as-is, so a spreadsheet would evaluate it.
    with app.app_context():
        admin_id = User.query.filter_by(username="admin").one().id
        db.session.add(
            Task(title='=HYPERLINK("http://evil")', project_id=world["ids"]["project_a"], creator_id=admin_id)
        )
        db.session.commit()

    r = client.get("/api/v1/tasks/export", headers=world["dev"])

    rows = list(csv.DictReader(io.StringIO(r.get_data(as_text=True))))
    titles = [row["title"] for row in rows]
    assert '\'=HYPERLINK("http://evil")' in titles
    assert all(not t.startswith(("=", "+", "-", "@")) for t in titles)


@pytest.mark.parametrize(
    "dangerous",
    ["=1+1", "+1", "-1", "@SUM(A1)", " =1+1", "   @x", "\t=1", "\r=1", "\n=1", " \t +cmd", "\x0b=1"],
)
def test_a_formula_cell_is_neutralised_whatever_whitespace_comes_first(dangerous):
    from src.api.v1.task_export import escape_cell

    assert escape_cell(dangerous) == "'" + dangerous


@pytest.mark.parametrize("harmless", ["hello", "a=b", " plain text", "1+1", "", "  ", "x\t=1", 5, None])
def test_ordinary_cells_are_left_alone(harmless):
    from src.api.v1.task_export import escape_cell

    assert escape_cell(harmless) == harmless


def test_an_imported_done_row_has_completed_at(app, client, world):
    file_field = _csv_file(
        [{"title": "Done already", "status": "done", "project_id": world["ids"]["project_a"]}],
        ["title", "status", "project_id"],
    )
    r = client.post(
        "/api/v1/tasks/import", headers=world["dev"], data={"file": file_field}, content_type="multipart/form-data"
    )

    assert r.status_code == 200 and r.json["created_count"] == 1
    with app.app_context():
        assert Task.query.filter_by(title="Done already").one().completed_at is not None
