"""A CSV exported from the API imports back to exactly what was exported.

Export prefixes a quote to any cell a spreadsheet would run as a formula. Import removes one such quote, and only
where the export could have put it, so a title that really starts with a quote is neither damaged nor mistaken for
an escape.
"""

import csv
import io
import random

import pytest

from src.api.v1.task_export import escape_cell, unescape_cell
from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User

TITLES = [
    "=1+1",
    "+1",
    "-1",
    "@sum",
    "=",
    "'=1+1",  # really starts with a quote
    "''=1+1",
    "'+1",
    "'-1",
    "'@x",
    "'",
    "'''@a",
    "'plain",
    "plain",
    "a=b",
    "x'=1",
    '=HYPERLINK("http://evil")',
    "- list item",
]


@pytest.mark.parametrize("value", TITLES + ["", " =lead", "\t+tab", "' =space", "=1\n=2"])
def test_unescape_inverts_escape(value):
    assert unescape_cell(escape_cell(value)) == value


def test_unescape_inverts_escape_on_random_strings():
    rng = random.Random(7)
    alphabet = ["'", "=", "+", "-", "@", " ", "\t", "a", "b", "1"]
    for _ in range(5000):
        value = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 8)))
        assert unescape_cell(escape_cell(value)) == value, repr(value)


@pytest.mark.parametrize("value", ["=1+1", "+1", "-1", "@sum", " =x", "'=1"])
def test_a_formula_like_cell_is_exported_with_a_leading_quote(value):
    assert escape_cell(value).startswith("'") and escape_cell(value) == "'" + value


@pytest.mark.parametrize("value", ["plain", "'plain", "a=b", "", "'", "1+1"])
def test_other_cells_are_exported_unchanged(value):
    assert escape_cell(value) == value


@pytest.mark.parametrize("value", ["plain", "'plain", "'", "a'=b", "''", "'x=1"])
def test_unescape_leaves_a_cell_that_was_not_escaped_alone(value):
    assert unescape_cell(value) == value


def test_non_strings_pass_through():
    assert escape_cell(5) == 5 and unescape_cell(None) is None


@pytest.fixture
def admin_with_titles(app, client):
    with app.app_context():
        team = Team(name="T")
        admin = User(email="a@x.com", username="admin", full_name="A", role="admin")
        admin.set_password("password123")
        db.session.add_all([team, admin])
        db.session.flush()
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.flush()
        for i, title in enumerate(TITLES):
            db.session.add(Task(title=title, description=title, project_id=project.id, creator_id=admin.id))
        db.session.commit()
        project_id = project.id
    token = client.post("/api/v1/auth/login", json={"username": "admin", "password": "password123"}).json[
        "access_token"
    ]
    return {"Authorization": f"Bearer {token}"}, project_id


def test_an_exported_csv_imports_back_to_the_same_titles_and_descriptions(app, client, admin_with_titles):
    headers, project_id = admin_with_titles
    exported = client.get("/api/v1/tasks/export", headers=headers).get_data(as_text=True)

    # What a reader of the export would feed back: the same columns, pointed at the same project.
    rows = list(csv.DictReader(io.StringIO(exported)))
    assert len(rows) == len(TITLES)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=["title", "description", "project_id"])
    writer.writeheader()
    for row in rows:
        writer.writerow({"title": row["title"], "description": row["description"], "project_id": project_id})

    r = client.post(
        "/api/v1/tasks/import",
        headers=headers,
        data={"file": (io.BytesIO(out.getvalue().encode()), "tasks.csv")},
        content_type="multipart/form-data",
    )

    assert r.status_code == 200 and r.json["error_count"] == 0, r.json
    with app.app_context():
        imported = Task.query.filter(Task.id > len(TITLES)).all()
        assert sorted(t.title for t in imported) == sorted(TITLES)
        assert sorted((t.description or "") for t in imported) == sorted(TITLES)


def test_the_export_file_itself_imports_without_edits_to_the_title_column(app, client, admin_with_titles):
    """The raw export has extra columns (id, created_at); import ignores what it does not know."""
    headers, _ = admin_with_titles
    exported = client.get("/api/v1/tasks/export", headers=headers).get_data(as_text=True)

    r = client.post(
        "/api/v1/tasks/import",
        headers=headers,
        data={"file": (io.BytesIO(exported.encode()), "tasks.csv")},
        content_type="multipart/form-data",
    )

    assert r.status_code == 200 and r.json["error_count"] == 0, r.json
    with app.app_context():
        imported = Task.query.filter(Task.id > len(TITLES)).all()
        assert sorted(t.title for t in imported) == sorted(TITLES)


def test_a_title_that_only_looks_escaped_is_kept_as_typed(app, client, admin_with_titles):
    headers, project_id = admin_with_titles
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=["title", "project_id"])
    writer.writeheader()
    writer.writerow({"title": "'hello", "project_id": project_id})
    writer.writerow({"title": "'=SUM(A1)", "project_id": project_id})  # the export's form of =SUM(A1)

    client.post(
        "/api/v1/tasks/import",
        headers=headers,
        data={"file": (io.BytesIO(out.getvalue().encode()), "tasks.csv")},
        content_type="multipart/form-data",
    )

    with app.app_context():
        titles = {t.title for t in Task.query.filter(Task.id > len(TITLES)).all()}
    assert titles == {"'hello", "=SUM(A1)"}
