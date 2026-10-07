"""database constraints: lowercase identifiers, time-entry range, case-insensitive team names, watcher cascade

The application already promises these; the database now enforces them for every writer.

- users.username and users.email must equal their lowercase form (ADR 0003's follow-up).
- time_entries.minutes is between 1 and 1440 (the API's own rule).
- team names are unique ignoring case (a unique index on lower(name), as for users).
- task_watchers' two foreign keys are ON DELETE CASCADE, so a bulk delete of a task or user clears the rows.

On SQLite (the local and test database) a CHECK can only be added by rebuilding the table; the rebuild loses the
expression indexes it cannot reflect, so they are created again afterwards.

A database that already holds a violation is not changed silently: the migration stops and names the row ids.
Downgrades are restore-only (see RUNBOOK.md); this one is written so that it still runs.

Revision ID: d8a1f3c5b7e2
Revises: c2e6a4b8f1d3
Create Date: 2026-10-07 12:00:00.000000

"""

from collections import defaultdict

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "d8a1f3c5b7e2"
down_revision = "c2e6a4b8f1d3"
branch_labels = None
depends_on = None

NAMING = {"fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s"}
WATCHER_KEYS = (("task_id", "tasks"), ("user_id", "users"))


def _team_name_collisions(bind):
    """Groups of team ids whose names differ only by case. Ids only."""
    groups = defaultdict(list)
    for team_id, name in bind.execute(sa.text("SELECT id, name FROM teams")):
        groups[name.lower()].append(team_id)
    return [sorted(ids) for ids in groups.values() if len(ids) > 1]


def _watcher_keys(cascade):
    """Replace both foreign keys of task_watchers with ones that do (or, on downgrade, do not) cascade."""
    options = {"ondelete": "CASCADE"} if cascade else {}
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for fk in sa.inspect(bind).get_foreign_keys("task_watchers"):
            op.drop_constraint(fk["name"], "task_watchers", type_="foreignkey")
        for column, target in WATCHER_KEYS:
            op.create_foreign_key(f"task_watchers_{column}_fkey", "task_watchers", target, [column], ["id"], **options)
        return
    # SQLite reflects the unnamed keys; the naming convention gives them names that can be dropped.
    with op.batch_alter_table("task_watchers", naming_convention=NAMING) as batch:
        for column, target in WATCHER_KEYS:
            batch.drop_constraint(f"fk_task_watchers_{column}_{target}", type_="foreignkey")
        for column, target in WATCHER_KEYS:
            batch.create_foreign_key(f"fk_task_watchers_{column}_{target}", target, [column], ["id"], **options)


USER_INDEXES = (
    ("ix_users_username_lower", "lower(username)"),
    ("ix_users_email_lower", "lower(email)"),
)


def _checks(add):
    """Add (or drop) the three CHECK constraints. PostgreSQL alters the tables; SQLite rebuilds them."""
    bind = op.get_bind()
    constraints = (
        ("users", "ck_users_username_lowercase", "username = lower(username)"),
        ("users", "ck_users_email_lowercase", "email = lower(email)"),
        ("time_entries", "ck_time_entries_minutes", "minutes BETWEEN 1 AND 1440"),
    )
    if bind.dialect.name == "postgresql":
        for table, name, condition in constraints:
            if add:
                op.create_check_constraint(name, table, condition)
            else:
                op.drop_constraint(name, table, type_="check")
        return
    for table in ("users", "time_entries"):
        with op.batch_alter_table(table, recreate="always") as batch:
            for owner, name, condition in constraints:
                if owner != table:
                    continue
                if add:
                    batch.create_check_constraint(name, condition)
                else:
                    batch.drop_constraint(name, type_="check")
    for name, expression in USER_INDEXES:
        op.execute(sa.text(f"CREATE UNIQUE INDEX IF NOT EXISTS {name} ON users ({expression})"))


def upgrade():
    bind = op.get_bind()

    problems = []
    for ids in _team_name_collisions(bind):
        problems.append(f"Team names of teams {ids} differ only by letter case")
    bad_minutes = [r[0] for r in bind.execute(sa.text("SELECT id FROM time_entries WHERE minutes < 1 OR minutes > 1440"))]
    if bad_minutes:
        problems.append(f"time entries {sorted(bad_minutes)} have minutes outside 1 to 1440")
    if problems:
        raise RuntimeError(
            "Cannot add the database constraints: "
            + "; ".join(problems)
            + ". Rename the teams or correct the entries, then run the migration again."
        )

    # Already lowercase for anything the application wrote; this only normalises older rows, so the CHECKs hold.
    bind.execute(sa.text("UPDATE users SET username = lower(username) WHERE username <> lower(username)"))
    bind.execute(sa.text("UPDATE users SET email = lower(email) WHERE email <> lower(email)"))

    op.create_index("ix_teams_name_lower", "teams", [sa.text("lower(name)")], unique=True)
    _checks(add=True)
    _watcher_keys(cascade=True)


def downgrade():
    _watcher_keys(cascade=False)
    _checks(add=False)
    op.drop_index("ix_teams_name_lower", table_name="teams")
