"""Creating something under an id the caller may not use answers the same whether that id exists or not,
so a manager or developer cannot probe which team and project ids exist (they got 400 for a missing one
and 403 for another team's). An admin may use every id and still gets the 400."""

import pytest

from src.extensions import db
from src.models.project import Project
from src.models.team import Team


@pytest.fixture
def other(app, manager_headers):
    """A team and a project the manager has no part in."""
    with app.app_context():
        team = Team(name="Elsewhere")
        db.session.add(team)
        db.session.commit()
        project = Project(name="Theirs", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        return {"team_id": team.id, "project_id": project.id}


def test_a_manager_cannot_tell_a_missing_team_from_another_team(client, manager_headers, other):
    missing = client.post("/api/v1/projects", headers=manager_headers, json={"name": "P", "team_id": 99999})
    theirs = client.post("/api/v1/projects", headers=manager_headers, json={"name": "P", "team_id": other["team_id"]})

    assert (missing.status_code, missing.json) == (theirs.status_code, theirs.json) == (403, {"error": "Access denied"})


def test_a_developer_cannot_tell_a_missing_project_from_another_team(client, auth_headers, other):
    missing = client.post("/api/v1/tasks", headers=auth_headers, json={"title": "T", "project_id": 99999})
    theirs = client.post("/api/v1/tasks", headers=auth_headers, json={"title": "T", "project_id": other["project_id"]})

    assert (missing.status_code, missing.json) == (theirs.status_code, theirs.json) == (403, {"error": "Access denied"})


def test_an_admin_still_gets_the_400_for_a_missing_team_or_project(client, admin_headers):
    team = client.post("/api/v1/projects", headers=admin_headers, json={"name": "P", "team_id": 99999})
    project = client.post("/api/v1/tasks", headers=admin_headers, json={"title": "T", "project_id": 99999})

    assert team.status_code == 400 and project.status_code == 400
