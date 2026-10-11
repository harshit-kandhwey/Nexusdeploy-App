"""Readiness checks behind GET /ready."""

from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from flask import current_app
from sqlalchemy import text

from ..extensions import db

# Read once per process: the scripts on disk do not change while it runs.
_head = {}
# Revisions already reported as ahead of this build, so a probe loop logs each one once.
_ahead_warned = set()


def _script_directory():
    return ScriptDirectory(current_app.extensions["migrate"].directory)


def migration_state():
    """
    Where the database schema stands relative to this build's migrations:
      at_head  the database is at the newest revision this build ships
      ahead    the database is at a revision this build does not know, which
               is what a rollback to an older image looks like (migrations are
               expand-only), so it is treated as ready
      behind   no revision or an older one: init_db has not run (or not finished)
      unknown  the migration scripts cannot be read
    """
    try:
        if "revision" not in _head:
            _head["revision"] = _script_directory().get_current_head()
        current = MigrationContext.configure(db.session.connection()).get_current_revision()
        if current == _head["revision"]:
            return "at_head"
        if current is None:
            return "behind"
        try:
            _script_directory().get_revision(current)
        except CommandError:
            # Indistinguishable from a corrupt revision row without more state; logged so an
            # operator can tell a rollback from a bad row. Still reported as ready.
            # Once per revision per process: a probe asks every few seconds and a rollback can last for hours.
            if current not in _ahead_warned:
                _ahead_warned.add(current)
                current_app.logger.warning("database is at revision %r, which this build does not ship", current)
            return "ahead"
        return "behind"
    except Exception:
        current_app.logger.exception("Migration state check failed")
        return "unknown"


def check_ready(redis_client):
    """Return (ready, details); ready means the app can serve real traffic."""
    details = {"database": "healthy", "redis": "healthy", "migrations": "unknown"}
    try:
        db.session.execute(text("SELECT 1"))
    except Exception as exc:
        current_app.logger.error("Readiness: database check failed: %s", exc)
        details["database"] = "unhealthy"
    else:
        details["migrations"] = migration_state()
    try:
        redis_client.ping()
    except Exception as exc:
        current_app.logger.error("Readiness: redis check failed: %s", exc)
        details["redis"] = "unhealthy"
    ready = (
        details["database"] == "healthy"
        and details["redis"] == "healthy"
        and details["migrations"] in ("at_head", "ahead")
    )
    return ready, details
