"""A list of N tasks, projects or teams costs the same number of SQL statements whatever N is.

`len(task.comments)` used to load every comment to count them and `task.creator` ran a query per row, so a page of
100 tasks cost hundreds of statements. The counts are now grouped queries and the related rows are loaded for the
whole page at once. Each endpoint is called with a small and a large data set (every row with its own creator,
assignee, project and team) and the two statement counts must be equal.
"""

from contextlib import contextmanager
from datetime import timedelta

import pytest
from conftest import reset_schema
from sqlalchemy import event

from src import create_app
from src.extensions import db
from src.models.attachment import Attachment
from src.models.comment import Comment
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.time_entry import TimeEntry
from src.models.types import utcnow
from src.models.user import User
from src.utils.pagination import encode_cursor


@contextmanager
def count_statements():
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(db.engine, "before_cursor_execute", record)


def seed(rows, parent_subtasks=0):
    """`rows` tasks, each with its own creator, assignee and project (in its own team) plus one of every child."""
    first_task = None
    for i in range(rows):
        team = Team(name=f"team {i}")
        db.session.add(team)
        db.session.flush()
        creator = User(email=f"c{i}@x.com", username=f"creator{i}", full_name="C", password_hash="x", team_id=team.id)
        assignee = User(email=f"a{i}@x.com", username=f"assignee{i}", full_name="A", password_hash="x", team_id=team.id)
        project = Project(name=f"project {i}", team_id=team.id)
        db.session.add_all([creator, assignee, project])
        db.session.flush()
        task = Task(
            title=f"task {i}", project_id=project.id, creator_id=creator.id, assignee_id=assignee.id, status="todo"
        )
        db.session.add(task)
        db.session.flush()
        first_task = first_task or task
        db.session.add_all(
            [
                Comment(content="c", task_id=task.id, author_id=creator.id),
                Comment(content="c2", task_id=task.id, author_id=assignee.id),
                Attachment(filename="f.pdf", storage_key=f"k{i}", task_id=task.id, uploaded_by=creator.id),
                TimeEntry(task_id=task.id, user_id=assignee.id, minutes=10 + i),
                TimeEntry(task_id=task.id, user_id=creator.id, minutes=5),
            ]
        )
        task.watchers.append(assignee)
        task.watchers.append(creator)
    for j in range(parent_subtasks):
        db.session.add(
            Task(
                title=f"sub {j}",
                project_id=first_task.project_id,
                creator_id=first_task.creator_id,
                parent_task_id=first_task.id,
            )
        )
    db.session.commit()
    return first_task.id


def _admin(client):
    with client.application.app_context():
        admin = User(email="root@x.com", username="root", full_name="R", role="admin")
        admin.set_password("admin123")
        db.session.add(admin)
        db.session.commit()
    token = client.post("/api/v1/auth/login", json={"username": "root", "password": "admin123"}).json["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _count(app, client, headers, rows, url, parent_subtasks=0):
    """Statements one GET costs against a database holding `rows` tasks (and what the first task's id is)."""
    with app.app_context():
        first = seed(rows, parent_subtasks)
    url = url.replace("{first}", str(first))
    with app.app_context(), count_statements() as statements:
        response = client.get(url, headers=headers)
    assert response.status_code == 200, response.get_json()
    return len(statements), response


def _cursor_everything():
    return encode_cursor(utcnow() + timedelta(days=1), 10**9)


ENDPOINTS = {
    "tasks": "/api/v1/tasks?per_page=100",
    "tasks by cursor": f"/api/v1/tasks?per_page=100&cursor={_cursor_everything()}",
    "projects": "/api/v1/projects?per_page=100",
    "projects by cursor": f"/api/v1/projects?per_page=100&cursor={_cursor_everything()}",
    "teams": "/api/v1/teams?per_page=100",
    "teams by cursor": f"/api/v1/teams?per_page=100&cursor={_cursor_everything()}",
    "search": "/api/v1/search?q=task",
    "subtasks": "/api/v1/tasks/{first}/subtasks",
}


@pytest.mark.parametrize("url", ENDPOINTS.values(), ids=ENDPOINTS.keys())
def test_a_list_costs_the_same_number_of_statements_for_few_rows_and_many(url):
    results = []
    for rows in (3, 12):
        app = create_app("testing")
        with app.app_context():
            reset_schema()
            db.create_all()
        client = app.test_client()
        headers = _admin(client)
        results.append(_count(app, client, headers, rows, url, parent_subtasks=rows)[0])
        with app.app_context():
            reset_schema()
            db.engine.dispose()

    small, large = results
    assert small == large, f"{small} statements for 3 rows but {large} for 12"
    assert large <= 30


def test_the_export_costs_the_same_number_of_statements_for_few_tasks_and_many():
    results = []
    for rows in (3, 12):
        app = create_app("testing")
        with app.app_context():
            reset_schema()
            db.create_all()
            # one user created every task, so the export serialises all of them
            owner = User(email="o@x.com", username="owner", full_name="O", role="admin", password_hash="x")
            db.session.add(owner)
            db.session.flush()
            team = Team(name="t")
            db.session.add(team)
            db.session.flush()
            project = Project(name="p", team_id=team.id)
            db.session.add(project)
            db.session.flush()
            for i in range(rows):
                task = Task(title=f"t{i}", project_id=project.id, creator_id=owner.id, assignee_id=owner.id)
                db.session.add(task)
                db.session.flush()
                db.session.add(Comment(content="c", task_id=task.id, author_id=owner.id))
                task.watchers.append(owner)
            db.session.commit()
            owner_id = owner.id
        client = app.test_client()
        owner_user = None
        with app.app_context():
            owner_user = db.session.get(User, owner_id)
            owner_user.set_password("admin123")
            db.session.commit()
        token = client.post("/api/v1/auth/login", json={"username": "owner", "password": "admin123"}).json[
            "access_token"
        ]
        with app.app_context(), count_statements() as statements:
            response = client.get(f"/api/v1/users/{owner_id}/export", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
        assert len(response.get_json()["created_tasks"]) == rows
        results.append(len(statements))
        with app.app_context():
            reset_schema()
            db.engine.dispose()

    assert results[0] == results[1], results


def test_the_counts_are_right_in_a_list_and_in_a_detail(app, client):
    headers = _admin(client)
    with app.app_context():
        first = seed(4, parent_subtasks=2)
        project_id = db.session.get(Task, first).project_id

    listed = {t["id"]: t for t in client.get("/api/v1/tasks?per_page=100", headers=headers).get_json()["tasks"]}
    detail = client.get(f"/api/v1/tasks/{first}", headers=headers).get_json()

    keys = ("subtask_count", "comment_count", "attachment_count", "watcher_count", "total_minutes")
    assert {k: listed[first][k] for k in keys} == {k: detail[k] for k in keys}
    assert {k: detail[k] for k in keys} == {
        "subtask_count": 2,
        "comment_count": 2,
        "attachment_count": 1,
        "watcher_count": 2,
        "total_minutes": 15,
    }
    assert listed[first]["project_name"] == "project 0"
    assert listed[first]["creator"]["username"] == "creator0" and listed[first]["assignee"]["username"] == "assignee0"

    project = client.get(f"/api/v1/projects/{project_id}", headers=headers).get_json()
    assert project["task_count"] == 3  # the task and its two subtasks
    listed_project = next(
        p
        for p in client.get("/api/v1/projects?per_page=100", headers=headers).get_json()["projects"]
        if p["id"] == project_id
    )
    assert listed_project["task_count"] == 3 and listed_project["team_name"] == "team 0"

    teams = client.get("/api/v1/teams?per_page=100", headers=headers).get_json()["teams"]
    team0 = next(t for t in teams if t["name"] == "team 0")
    assert (team0["member_count"], team0["project_count"]) == (2, 1)


def test_a_task_with_no_children_reports_zeros(app, client):
    headers = _admin(client)
    with app.app_context():
        team = Team(name="solo")
        user = User(email="s@x.com", username="solo", full_name="S", password_hash="x")
        db.session.add_all([team, user])
        db.session.flush()
        project = Project(name="p", team_id=team.id)
        db.session.add(project)
        db.session.flush()
        task = Task(title="bare", project_id=project.id, creator_id=user.id)
        db.session.add(task)
        db.session.commit()
        task_id = task.id

    detail = client.get(f"/api/v1/tasks/{task_id}", headers=headers).get_json()
    listed = client.get("/api/v1/tasks?per_page=100", headers=headers).get_json()["tasks"][0]

    for body in (detail, listed):
        assert [body[k] for k in ("subtask_count", "comment_count", "attachment_count", "watcher_count")] == [0] * 4
        assert body["total_minutes"] == 0


def test_a_long_id_list_is_counted_in_chunks(app):
    """More ids than fit in one IN list are split into chunks, and the counts of every chunk are merged."""
    from src.models.preload import _CHUNK, task_counts

    total = 2 * _CHUNK + 200
    with app.app_context():
        team = Team(name="chunks")
        db.session.add(team)
        db.session.flush()
        user = User(email="chunk@x.com", username="chunker", full_name="C", password_hash="x", team_id=team.id)
        project = Project(name="p", team_id=team.id)
        db.session.add_all([user, project])
        db.session.flush()
        tasks = [Task(title="t", project_id=project.id, creator_id=user.id) for _ in range(total)]
        db.session.add_all(tasks)
        db.session.flush()
        # one task in each chunk, and the last id of the list, each with a different number of comments
        wanted = {tasks[0].id: 1, tasks[_CHUNK + 5].id: 2, tasks[-1].id: 3}
        for task_id, comments in wanted.items():
            for n in range(comments):
                db.session.add(Comment(content=f"c{n}", task_id=task_id, author_id=user.id))
        db.session.commit()

        counts = task_counts(tasks)

    assert len(counts) == total
    assert {task_id: counts[task_id]["comment_count"] for task_id in wanted} == wanted
    assert sum(c["comment_count"] for c in counts.values()) == sum(wanted.values())
