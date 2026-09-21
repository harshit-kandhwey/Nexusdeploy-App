"""
N1: list endpoints order by newest first, and rows created at the same instant come in a fixed order
(highest id first). Without that, a page boundary inside a run of equal timestamps can repeat or skip rows.
"""

from datetime import datetime, timezone

import pytest

from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User

INSTANT = datetime(2099, 1, 1, tzinfo=timezone.utc)  # newer than every fixture row, so these rows lead the list
COUNT = 5


def _rows(kind, team_id, admin_id):
    """COUNT rows of one kind, all created at the same instant. Returns their ids after committing."""
    for i in range(COUNT):
        if kind == "teams":
            row = Team(name=f"Tie {i}", created_at=INSTANT)
        elif kind == "users":
            row = User(email=f"tie{i}@x.com", username=f"tie{i}", full_name="T", team_id=team_id, created_at=INSTANT)
            row.set_password("password123")
        elif kind == "projects":
            row = Project(name=f"Tie {i}", team_id=team_id, created_at=INSTANT)
        else:
            project = db.session.query(Project).first()
            row = Task(title=f"Tie {i}", project_id=project.id, creator_id=admin_id, created_at=INSTANT)
        db.session.add(row)
    db.session.commit()
    return [
        r.id
        for r in db.session.query({"teams": Team, "users": User, "projects": Project, "tasks": Task}[kind]).filter_by(
            created_at=INSTANT
        )
    ]


@pytest.mark.parametrize("kind", ["teams", "users", "projects", "tasks"])
def test_rows_with_the_same_timestamp_are_listed_by_descending_id_without_repeats_or_gaps(
    app, client, admin_headers, kind
):
    with app.app_context():
        team = Team.query.first()
        admin = User.query.filter_by(username="adminuser").first()
        db.session.add(Project(name="Seed", team_id=team.id))
        db.session.commit()
        ids = _rows(kind, team.id, admin.id)

    seen = []
    for page in (1, 2, 3):
        r = client.get(f"/api/v1/{kind}?per_page=2&page={page}", headers=admin_headers)
        assert r.status_code == 200
        seen += [row["id"] for row in r.json[kind]]

    assert seen[:COUNT] == sorted(ids, reverse=True)
    assert len(set(seen)) == len(seen)
