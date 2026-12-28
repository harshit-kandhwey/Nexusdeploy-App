"""
The task and project ETags cover every returned value, not only the row's own updated_at: a change to another row
(a comment, a count, a renamed user) moves the tag, and an If-Match read before it is 412.
"""

from unittest.mock import patch

import pytest

from src.extensions import db
from src.models import task as task_model
from src.models.attachment import Attachment
from src.models.comment import Comment
from src.models.project import Project
from src.models.task import Task, task_watchers
from src.models.team import Team
from src.models.time_entry import TimeEntry
from src.models.user import User


@pytest.fixture
def ids(app, client, admin_headers):
    """A task assigned to testuser, with one comment, attachment and time entry to be edited or removed."""
    with app.app_context():
        user = User.query.filter_by(username="testuser").first()
        project = Project(name="Project", team_id=user.team_id)
        db.session.add(project)
        db.session.flush()
        task = Task(title="T", project_id=project.id, creator_id=user.id, assignee_id=user.id)
        db.session.add(task)
        db.session.flush()
        comment = Comment(content="first", task_id=task.id, author_id=user.id)
        attachment = Attachment(filename="a.txt", storage_key="k1", task_id=task.id, uploaded_by=user.id)
        entry = TimeEntry(task_id=task.id, user_id=user.id, minutes=5)
        db.session.add_all([comment, attachment, entry])
        db.session.commit()
        return {
            "user": user.id,
            "team": user.team_id,
            "project": project.id,
            "task": task.id,
            "comment": comment.id,
            "attachment": attachment.id,
            "entry": entry.id,
        }


def _add(row):
    db.session.add(row)


def _set(model, row_id, **values):
    row = db.session.get(model, row_id)
    for name, value in values.items():
        setattr(row, name, value)


def _delete(model, row_id):
    db.session.delete(db.session.get(model, row_id))


def _subtask(i):
    _add(Task(title="S", project_id=i["project"], creator_id=i["user"], parent_task_id=i["task"]))


TASK_CHANGES = {
    "subtask_added": _subtask,
    "comment_added": lambda i: _add(Comment(content="more", task_id=i["task"], author_id=i["user"])),
    "comment_edited": lambda i: _set(Comment, i["comment"], content="edited"),
    "comment_removed": lambda i: _delete(Comment, i["comment"]),
    "attachment_added": lambda i: _add(
        Attachment(filename="b.txt", storage_key="k2", task_id=i["task"], uploaded_by=i["user"])
    ),
    "attachment_scanned": lambda i: _set(Attachment, i["attachment"], scan_status="clean"),
    "watcher_added": lambda i: db.session.execute(task_watchers.insert().values(task_id=i["task"], user_id=i["user"])),
    "time_logged": lambda i: _add(TimeEntry(task_id=i["task"], user_id=i["user"], minutes=30)),
    "time_corrected": lambda i: _set(TimeEntry, i["entry"], minutes=90),
    "project_renamed": lambda i: _set(Project, i["project"], name="Renamed"),
    "user_renamed": lambda i: _set(User, i["user"], full_name="New Name"),
}

PROJECT_CHANGES = {
    "task_added": lambda i: _add(Task(title="N", project_id=i["project"], creator_id=i["user"])),
    "task_removed": lambda i: _delete(Task, i["task"]),
    "team_renamed": lambda i: _set(Team, i["team"], name="Renamed team"),
}

CASES = [("tasks", name) for name in TASK_CHANGES] + [("projects", name) for name in PROJECT_CHANGES]


@pytest.mark.parametrize("kind,change", CASES)
def test_the_etag_moves_with_a_value_that_comes_from_another_row(app, client, admin_headers, ids, kind, change):
    url = f"/api/v1/{kind}/{ids[kind[:-1]]}"
    before = client.get(url, headers=admin_headers)

    with app.app_context():
        {**TASK_CHANGES, **PROJECT_CHANGES}[change](ids)
        db.session.commit()

    after = client.get(url, headers=admin_headers)
    assert after.json != before.json and after.json["updated_at"] == before.json["updated_at"]
    assert after.headers["ETag"] != before.headers["ETag"]

    stale = {**admin_headers, "If-Match": before.headers["ETag"]}
    assert client.put(url, headers=stale, json={"description": "x"}).status_code == 412
    assert client.get(url, headers=admin_headers).json["description"] == after.json["description"]

    current = {**admin_headers, "If-Match": after.headers["ETag"]}
    assert client.put(url, headers=current, json={"description": "x"}).status_code == 200


@pytest.mark.parametrize("kind", ["tasks", "projects"])
def test_put_answers_with_the_etag_the_next_get_gives(client, admin_headers, ids, kind):
    url = f"/api/v1/{kind}/{ids[kind[:-1]]}"
    put = client.put(url, headers=admin_headers, json={"description": "changed"})
    assert put.status_code == 200
    assert put.headers["ETag"] == client.get(url, headers=admin_headers).headers["ETag"]


def test_the_task_etag_does_not_depend_on_the_order_the_database_returns_rows(app, client, admin_headers, ids):
    """Neither list has an ORDER BY, so PostgreSQL may return the same rows in another order after an update."""
    with app.app_context():
        _add(Comment(content="second", task_id=ids["task"], author_id=ids["user"]))
        _add(Attachment(filename="b.txt", storage_key="k2", task_id=ids["task"], uploaded_by=ids["user"]))
        db.session.commit()
    url = f"/api/v1/tasks/{ids['task']}"
    before = client.get(url, headers=admin_headers)

    comments, attachments = task_model.comments_to_dicts, task_model.attachments_to_dicts
    with patch.object(task_model, "comments_to_dicts", lambda rows: comments(rows)[::-1]):
        with patch.object(task_model, "attachments_to_dicts", lambda rows: attachments(rows)[::-1]):
            after = client.get(url, headers=admin_headers)

    assert after.json["comments"] == before.json["comments"][::-1]
    assert after.headers["ETag"] == before.headers["ETag"]
