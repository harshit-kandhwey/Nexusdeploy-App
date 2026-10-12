"""
Counts and related rows for a whole page of tasks, projects or teams, in a fixed number of queries.

`len(task.comments)` loads every comment of the task to count them, and `task.creator` runs a query per row
unless that user is already loaded, so a page of 100 tasks used to cost several hundred statements. These
helpers count in the database (one grouped query per kind, whatever the page size) and load the rows a
serialiser will touch into the session's identity map, where a lazy many-to-one reads them without a query.

A list route calls tasks_to_dicts (or projects_to_dicts, teams_to_dicts). A single object needs no call:
its to_dict falls back to counting just itself.
"""

from sqlalchemy import func

from ..extensions import db

# Stay well under the bind-parameter limit of SQLite (999) for a long id list, such as a GDPR export.
_CHUNK = 500


def _chunks(ids):
    ids = list(ids)
    for start in range(0, len(ids), _CHUNK):
        end = start + _CHUNK
        yield ids[start:end]


def _grouped(key_column, value_expression, ids):
    """{key: value} from one grouped query per chunk of ids (a key with no rows is simply absent)."""
    result = {}
    for chunk in _chunks(ids):
        for key, value in (
            db.session.query(key_column, value_expression).filter(key_column.in_(chunk)).group_by(key_column)
        ):
            result[key] = value
    return result


def load_related(items, foreign_key, model):
    """
    Load the `model` rows that `items` point at through attribute `foreign_key` (for example "creator_id"), into
    the session, so the relationship attribute that follows that key needs no query of its own. The session's
    identity map holds its objects only weakly: the caller must keep the returned list alive until it has
    serialised the items, or the rows are collected and loaded again one by one.
    """
    ids = {getattr(item, foreign_key) for item in items} - {None}
    loaded = []
    for chunk in _chunks(ids):
        loaded.extend(model.query.filter(model.id.in_(chunk)).all())
    return loaded


def task_counts(tasks):
    """{task id: the five counts Task.to_dict reports}, for tasks that have been saved."""
    from .attachment import Attachment
    from .comment import Comment
    from .task import Task, task_watchers
    from .time_entry import TimeEntry

    ids = [t.id for t in tasks if t.id is not None]
    subtasks = _grouped(Task.parent_task_id, func.count(Task.id), ids)
    comments = _grouped(Comment.task_id, func.count(Comment.id), ids)
    attachments = _grouped(Attachment.task_id, func.count(Attachment.id), ids)
    watchers = _grouped(task_watchers.c.task_id, func.count(task_watchers.c.user_id), ids)
    minutes = _grouped(TimeEntry.task_id, func.sum(TimeEntry.minutes), ids)
    return {
        task_id: {
            "subtask_count": subtasks.get(task_id, 0),
            "comment_count": comments.get(task_id, 0),
            "attachment_count": attachments.get(task_id, 0),
            "watcher_count": watchers.get(task_id, 0),
            "total_minutes": int(minutes.get(task_id, 0) or 0),
        }
        for task_id in ids
    }


def project_counts(projects):
    from .task import Task

    ids = [p.id for p in projects if p.id is not None]
    tasks = _grouped(Task.project_id, func.count(Task.id), ids)
    return {project_id: {"task_count": tasks.get(project_id, 0)} for project_id in ids}


def team_counts(teams):
    from .project import Project
    from .user import User

    ids = [t.id for t in teams if t.id is not None]
    members = _grouped(User.team_id, func.count(User.id), ids)
    projects = _grouped(Project.team_id, func.count(Project.id), ids)
    return {
        team_id: {"member_count": members.get(team_id, 0), "project_count": projects.get(team_id, 0)} for team_id in ids
    }


_ZERO = {
    "task": {"subtask_count": 0, "comment_count": 0, "attachment_count": 0, "watcher_count": 0, "total_minutes": 0},
    "project": {"task_count": 0},
    "team": {"member_count": 0, "project_count": 0},
}


def _own_counts(item, kind, counter):
    """The counts a to_dict reports: those a list route attached (used once), else counted for this object."""
    attached = item.__dict__.pop("_counts", None)
    if attached is not None:
        return attached
    if item.id is None:
        return dict(_ZERO[kind])  # a copy: a caller that edits the result must not change every later one
    return counter([item])[item.id]


def counts_of_task(task):
    return _own_counts(task, "task", task_counts)


def counts_of_project(project):
    return _own_counts(project, "project", project_counts)


def counts_of_team(team):
    return _own_counts(team, "team", team_counts)


def _attach(items, counts):
    for item in items:
        if item.id is not None:
            item._counts = counts[item.id]


def _drop_counts(items):
    """Remove any snapshot a to_dict did not consume (one raised): the next to_dict must count afresh."""
    for item in items:
        item.__dict__.pop("_counts", None)


def tasks_to_dicts(tasks, **options):
    """to_dict for every task, with the counts and the project, creator and assignee loaded for all at once."""
    from .project import Project
    from .user import User

    tasks = list(tasks)
    _attach(tasks, task_counts(tasks))
    try:
        keep = [  # held until every task is serialised
            load_related(tasks, "project_id", Project),
            load_related(tasks, "creator_id", User),
            load_related(tasks, "assignee_id", User),
        ]
        dicts = [task.to_dict(**options) for task in tasks]
        del keep
        return dicts
    finally:
        _drop_counts(tasks)


def projects_to_dicts(projects):
    from .team import Team

    projects = list(projects)
    _attach(projects, project_counts(projects))
    try:
        keep = load_related(projects, "team_id", Team)
        dicts = [project.to_dict() for project in projects]
        del keep
        return dicts
    finally:
        _drop_counts(projects)


def teams_to_dicts(teams):
    teams = list(teams)
    _attach(teams, team_counts(teams))
    try:
        return [team.to_dict() for team in teams]
    finally:
        _drop_counts(teams)


def comments_to_dicts(comments):
    from .user import User

    comments = list(comments)
    keep = load_related(comments, "author_id", User)
    dicts = [comment.to_dict() for comment in comments]
    del keep
    return dicts


def attachments_to_dicts(attachments):
    from .user import User

    attachments = list(attachments)
    keep = load_related(attachments, "uploaded_by", User)
    dicts = [attachment.to_dict() for attachment in attachments]
    del keep
    return dicts


def time_entries_to_dicts(entries):
    from .user import User

    entries = list(entries)
    keep = load_related(entries, "user_id", User)
    dicts = [entry.to_dict() for entry in entries]
    del keep
    return dicts


def audit_logs_to_dicts(rows):
    from .user import User

    rows = list(rows)
    keep = load_related(rows, "user_id", User)
    dicts = [row.to_dict() for row in rows]
    del keep
    return dicts
