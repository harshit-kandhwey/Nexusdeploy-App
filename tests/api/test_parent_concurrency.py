"""Parent changes under concurrency (row locks: PostgreSQL).

Two requests that make each other the parent used to deadlock and the loser was a 500; it is now a retryable 409.
`POST /tasks` with a parent locked nothing, so a subtask could be created under a task that another request was
just turning into a subtask itself, leaving two levels.
"""

import os
import threading
from unittest.mock import patch

import pytest

from src.api.v1 import tasks as tasks_module
from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.user import User

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"), reason="row locks need PostgreSQL"
)


@pytest.fixture
def two_tasks(app, client, auth_headers):
    with app.app_context():
        user = User.query.filter_by(username="testuser").first()
        project = Project(name="P", team_id=user.team_id)
        db.session.add(project)
        db.session.flush()
        first = Task(title="one", project_id=project.id, creator_id=user.id)
        second = Task(title="two", project_id=project.id, creator_id=user.id)
        db.session.add_all([first, second])
        db.session.commit()
        return project.id, first.id, second.id


def _run(app, jobs):
    """Run each (name, callable(client)) in its own thread; return {name: response}."""
    results = {}

    def go(name, job):
        results[name] = job(app.test_client())

    threads = [threading.Thread(target=go, args=item) for item in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return results


def test_two_tasks_made_each_others_parent_at_once_leave_one_winner_and_one_409(app, two_tasks, auth_headers):
    _, first, second = two_tasks
    meet = threading.Barrier(2)
    original = tasks_module.resolve_entity

    def meet_once_the_own_row_is_locked(*args, **kwargs):
        found = original(*args, **kwargs)
        if args[1] is Task:
            try:
                meet.wait(timeout=5)  # both hold their own task's lock; each now wants the other's
            except threading.BrokenBarrierError:
                pass
        return found

    with patch.object(tasks_module, "resolve_entity", meet_once_the_own_row_is_locked):
        results = _run(
            app,
            [
                ("a", lambda c: c.put(f"/api/v1/tasks/{first}", headers=auth_headers, json={"parent_task_id": second})),
                ("b", lambda c: c.put(f"/api/v1/tasks/{second}", headers=auth_headers, json={"parent_task_id": first})),
            ],
        )

    codes = sorted(r.status_code for r in results.values())
    assert codes == [200, 409], [(k, r.status_code, r.get_json()) for k, r in results.items()]
    loser = next(r for r in results.values() if r.status_code == 409)
    assert "retry" in loser.get_json()["error"].lower()
    with app.app_context():
        parents = {t.id: t.parent_task_id for t in Task.query.all()}
        assert sum(1 for p in parents.values() if p is not None) == 1  # never both


def test_a_subtask_cannot_be_created_under_a_task_that_is_becoming_a_subtask(app, two_tasks, auth_headers):
    """B creates a child of `first` while A makes `first` a child of `second`: the result must not be two levels."""
    project_id, first, second = two_tasks
    holding = threading.Event()
    release = threading.Event()
    original = tasks_module.resolve_entity

    def hold_after_locking_own_row(*args, **kwargs):
        found = original(*args, **kwargs)
        if args[1] is Task and not holding.is_set():
            holding.set()
            release.wait(timeout=10)  # A holds the lock on `first` until B has reached its own check
        return found

    outcome = {}

    def a(client):
        return client.put(f"/api/v1/tasks/{first}", headers=auth_headers, json={"parent_task_id": second})

    def b(client):
        holding.wait(timeout=10)
        timer = threading.Timer(1.0, release.set)  # let B block on the lock (or, unlocked, pass its check)
        timer.start()
        response = client.post(
            "/api/v1/tasks",
            headers=auth_headers,
            json={"title": "child", "project_id": project_id, "parent_task_id": first},
        )
        timer.cancel()
        release.set()
        return response

    with patch.object(tasks_module, "resolve_entity", hold_after_locking_own_row):
        outcome = _run(app, [("a", a), ("b", b)])

    assert outcome["a"].status_code == 200, outcome["a"].get_json()
    assert outcome["b"].status_code == 400, outcome["b"].get_json()
    assert "subtask" in outcome["b"].get_json()["error"]
    with app.app_context():
        child_count = Task.query.filter_by(title="child").count()
        assert child_count == 0
