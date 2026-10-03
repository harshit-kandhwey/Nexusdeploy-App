"""
G1: search across tasks (title, description) and projects (name).

Ranked full-text search (`to_tsvector`/`plainto_tsquery`) when the app runs
against PostgreSQL; a portable case-insensitive substring match otherwise
(SQLite, used only for local dev and the default test run). Both need no
extra extension. Trigram/fuzzy matching (`pg_trgm`) is not implemented: it
needs a Postgres extension installed with elevated privilege, which the
app's least-privilege runtime role does not have and `init_db` does not
request — a real limitation, recorded rather than worked around.
"""

from sqlalchemy import false, func, or_

from ..extensions import db
from ..models.project import Project
from ..models.task import Task

MAX_RESULTS_PER_TYPE = 20


def _is_postgres(dialect_name=None):
    return (dialect_name or db.engine.dialect.name) == "postgresql"


def _escape_like(term):
    return term.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")


def _task_matches(term, dialect_name=None):
    if _is_postgres(dialect_name):
        haystack = func.to_tsvector("english", Task.title + " " + func.coalesce(Task.description, ""))
        return haystack.op("@@")(func.plainto_tsquery("english", term))
    pattern = f"%{_escape_like(term)}%"
    return or_(Task.title.ilike(pattern, escape="\\"), Task.description.ilike(pattern, escape="\\"))


def _project_matches(term, dialect_name=None):
    if _is_postgres(dialect_name):
        haystack = func.to_tsvector("english", Project.name)
        return haystack.op("@@")(func.plainto_tsquery("english", term))
    pattern = f"%{_escape_like(term)}%"
    return Project.name.ilike(pattern, escape="\\")


def _scope_to_team(query, id_column, user):
    """Restrict query to rows whose id_column value is one of the caller's team's
    project ids. An admin is not restricted. The project ids are a subquery, so the
    database does the filtering rather than the team's projects being loaded first."""
    if user.role == "admin":
        return query
    if user.team_id is None:
        return query.filter(false())  # no team means no rows, not an error
    team_project_ids = db.select(Project.id).where(Project.team_id == user.team_id)
    return query.filter(id_column.in_(team_project_ids))


def search_tasks_and_projects(term, user):
    """
    Tasks and projects whose text matches term, most-relevant/newest first, scoped to
    the caller's team (an admin sees everything). Each list is capped at
    MAX_RESULTS_PER_TYPE. Returns (tasks, projects).
    """
    task_query = _scope_to_team(Task.query.filter(_task_matches(term)), Task.project_id, user)
    project_query = _scope_to_team(Project.query.filter(_project_matches(term)), Project.id, user)

    if _is_postgres():
        task_rank = func.ts_rank(
            func.to_tsvector("english", Task.title + " " + func.coalesce(Task.description, "")),
            func.plainto_tsquery("english", term),
        )
        task_query = task_query.order_by(task_rank.desc(), Task.id.desc())
        project_rank = func.ts_rank(func.to_tsvector("english", Project.name), func.plainto_tsquery("english", term))
        project_query = project_query.order_by(project_rank.desc(), Project.id.desc())
    else:
        task_query = task_query.order_by(Task.created_at.desc(), Task.id.desc())
        project_query = project_query.order_by(Project.created_at.desc(), Project.id.desc())

    return (
        task_query.limit(MAX_RESULTS_PER_TYPE).all(),
        project_query.limit(MAX_RESULTS_PER_TYPE).all(),
    )
