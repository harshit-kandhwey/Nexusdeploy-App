"""A caller outside the team must not hold the row lock of a task or project they cannot see (PostgreSQL).

PUT /tasks/{id} and PUT /projects/{id} lock the row before the If-Match check. The team check has to come first,
otherwise an outsider's request (answered 404) still holds the lock for its whole length and a team member's own
PUT on the same row waits behind it.
"""

import os
import threading
import time
from unittest.mock import patch

import pytest

from src.api.v1 import projects as projects_module
from src.api.v1 import tasks as tasks_module
from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"), reason="row locks need PostgreSQL"
)

HOLD_SECONDS = 1.5  # how long the outsider's request stays inside its transaction


@pytest.fixture
def outsider_headers(client, auth_headers):
    """A manager of a different team (managers may call PUT /projects, so one outsider fits both routes)."""
    with client.application.app_context():
        team = Team(name="Other Team")
        db.session.add(team)
        db.session.commit()
        outsider = User(
            email="outsider@test.com", username="outsider", full_name="Outsider", role="manager", team_id=team.id
        )
        outsider.set_password("outsider123")
        db.session.add(outsider)
        db.session.commit()
    login = client.post("/api/v1/auth/login", json={"username": "outsider", "password": "outsider123"})
    return {"Authorization": f'Bearer {login.json["access_token"]}'}


@pytest.fixture
def project_and_task(client, auth_headers):
    with client.application.app_context():
        user = User.query.filter_by(username="testuser").first()
        project = Project(name="P", team_id=user.team_id)
        db.session.add(project)
        db.session.flush()
        task = Task(title="T", project_id=project.id, creator_id=user.id)
        db.session.add(task)
        db.session.commit()
        return project.id, task.id


def _insider_wait_while_outsider_is_held(app, module, url, outsider_headers, insider_headers):
    """
    Start the outsider's PUT and hold it just after its row lock (at the point it answers 404); once it is held,
    send the insider's PUT on the same row and return (insider seconds, insider status, outsider status).
    """
    held = threading.Event()
    real_not_found = module.not_found
    outsider_status = []

    def slow_not_found(*args, **kwargs):
        held.set()
        time.sleep(HOLD_SECONDS)
        return real_not_found(*args, **kwargs)

    def outsider():
        with app.test_client() as own:
            outsider_status.append(own.put(url, headers=outsider_headers, json={"description": "x"}).status_code)

    with patch.object(module, "not_found", slow_not_found):
        thread = threading.Thread(target=outsider)
        thread.start()
        assert held.wait(timeout=10), "the outsider's request never reached its 404"
        with app.test_client() as own:
            started = time.monotonic()
            response = own.put(url, headers=insider_headers, json={"description": "insider"})
            elapsed = time.monotonic() - started
        thread.join(timeout=30)
    return elapsed, response.status_code, outsider_status


def test_an_outsider_put_on_a_task_does_not_make_a_team_member_wait(
    app, client, auth_headers, outsider_headers, project_and_task
):
    _, task_id = project_and_task
    elapsed, insider_status, outsider_status = _insider_wait_while_outsider_is_held(
        app, tasks_module, f"/api/v1/tasks/{task_id}", outsider_headers, auth_headers
    )
    assert outsider_status == [404]
    assert insider_status == 200
    assert elapsed < HOLD_SECONDS / 2, f"the team member waited {elapsed:.2f}s behind an outsider"


def test_an_outsider_put_on_a_project_does_not_make_a_team_member_wait(
    app, client, auth_headers, manager_headers, outsider_headers, project_and_task
):
    project_id, _ = project_and_task
    elapsed, insider_status, outsider_status = _insider_wait_while_outsider_is_held(
        app, projects_module, f"/api/v1/projects/{project_id}", outsider_headers, manager_headers
    )
    assert outsider_status == [404]
    assert insider_status == 200
    assert elapsed < HOLD_SECONDS / 2, f"the team member waited {elapsed:.2f}s behind an outsider"
