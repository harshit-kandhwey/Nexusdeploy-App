"""The database enforces what the application already promises (migration d8a1f3c5b7e2).

Lowercase user identifiers, the time-entry range and case-insensitive team names no longer depend on every
write going through the application, and deleting a task or a user clears its watcher rows by itself.
Model-level checks run on whatever database the suite uses; the migration is also run against its own
previous revision, with rows that would break it.
"""

import pytest
from conftest import reset_schema
from flask_migrate import downgrade, upgrade
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from src import create_app
from src.extensions import db
from src.models.project import Project
from src.models.task import Task, task_watchers
from src.models.team import Team
from src.models.time_entry import TimeEntry
from src.models.user import User

BEFORE = "c2e6a4b8f1d3"


def _user(name="bob", **kw):
    fields = {"email": f"{name}@example.com", "username": name, "full_name": "B", "password_hash": "x", **kw}
    return User(**fields)


def _messages(error):
    """The text of an exception and everything it was raised from (flask-migrate turns a failure into SystemExit)."""
    parts = []
    while error is not None:
        parts.append(str(error))
        error = error.__cause__ or error.__context__
    return " | ".join(parts)


def _task(user, team):
    project = Project(name="p", team_id=team.id)
    db.session.add(project)
    db.session.flush()
    task = Task(title="t", project_id=project.id, creator_id=user.id)
    db.session.add(task)
    db.session.flush()
    return task


# ── the models carry the constraints (create_all on the suite's database) ──────────────────────────────


@pytest.mark.parametrize("field", ["username", "email"])
def test_a_mixed_case_identifier_is_refused_by_the_database(app, field):
    with app.app_context():
        user = _user(**{field: "MixedCase@Example.com" if field == "email" else "MixedCase"})
        db.session.add(user)
        with pytest.raises(IntegrityError):
            db.session.flush()
        db.session.rollback()


@pytest.mark.parametrize("minutes", [0, -5, 1441])
def test_a_time_entry_outside_one_to_1440_minutes_is_refused(app, minutes):
    with app.app_context():
        team = Team(name="t")
        user = _user()
        db.session.add_all([team, user])
        db.session.flush()
        task = _task(user, team)
        db.session.add(TimeEntry(task_id=task.id, user_id=user.id, minutes=minutes))
        with pytest.raises(IntegrityError):
            db.session.flush()
        db.session.rollback()


@pytest.mark.parametrize("minutes", [1, 1440])
def test_the_edges_of_the_time_entry_range_are_accepted(app, minutes):
    with app.app_context():
        team = Team(name="t")
        user = _user()
        db.session.add_all([team, user])
        db.session.flush()
        task = _task(user, team)
        db.session.add(TimeEntry(task_id=task.id, user_id=user.id, minutes=minutes))
        db.session.flush()
        db.session.rollback()


def test_team_names_are_unique_whatever_the_case(app):
    with app.app_context():
        db.session.add(Team(name="Alpha"))
        db.session.flush()
        db.session.add(Team(name="alpha"))
        with pytest.raises(IntegrityError):
            db.session.flush()
        db.session.rollback()


def test_the_team_routes_answer_409_for_a_name_that_differs_only_by_case(client, admin_headers):
    first = client.post("/api/v1/teams", json={"name": "Platform"}, headers=admin_headers)
    assert first.status_code == 201
    again = client.post("/api/v1/teams", json={"name": "platform"}, headers=admin_headers)
    assert again.status_code == 409 and again.get_json() == {"error": "Team name already exists"}
    other = client.post("/api/v1/teams", json={"name": "Other"}, headers=admin_headers)
    renamed = client.put(f"/api/v1/teams/{other.get_json()['id']}", json={"name": "PLATFORM"}, headers=admin_headers)
    assert renamed.status_code == 409


def test_the_watcher_foreign_keys_cascade_in_the_models():
    options = {fk.parent.name: fk.ondelete for fk in task_watchers.foreign_keys}
    assert options == {"task_id": "CASCADE", "user_id": "CASCADE"}


# ── the migration ──────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def migration_app():
    app = create_app("testing")
    with app.app_context():
        reset_schema()
        yield app
        reset_schema()
        db.engine.dispose()


def _index_names(table):
    """Index names including expression indexes, which SQLAlchemy's inspector does not list on SQLite."""
    if db.engine.dialect.name == "sqlite":
        rows = db.session.execute(text(f"PRAGMA index_list({table})")).all()
        return {r[1] for r in rows}
    return {i["name"] for i in inspect(db.engine).get_indexes(table)}


def _on_postgres():
    return db.engine.dialect.name == "postgresql"


def _seed_before(minutes=30, team_names=("Alpha",)):
    """Rows written under the previous schema, through the models (the migration adds no column)."""
    teams = [Team(name=n) for n in team_names]
    user = _user()
    db.session.add_all([*teams, user])
    db.session.flush()
    task = _task(user, teams[0])
    db.session.add(TimeEntry(task_id=task.id, user_id=user.id, minutes=minutes))
    db.session.commit()
    return task, user


def test_upgrade_adds_the_constraints_to_a_populated_database(migration_app):
    upgrade(revision=BEFORE)
    _seed_before()

    upgrade()

    assert "ix_teams_name_lower" in _index_names("teams")
    found = {c["name"] for t in ("users", "time_entries") for c in inspect(db.engine).get_check_constraints(t)}
    assert {"ck_users_username_lowercase", "ck_users_email_lowercase", "ck_time_entries_minutes"} <= found
    # The rebuild SQLite needs for a CHECK must not cost the users table its expression indexes.
    assert {"ix_users_username_lower", "ix_users_email_lower"} <= _index_names("users")


def test_upgrade_stops_on_team_names_that_differ_only_by_case(migration_app):
    upgrade(revision=BEFORE)
    _seed_before(team_names=("Alpha", "alpha"))

    with pytest.raises((Exception, SystemExit)) as exc:
        upgrade()

    message = _messages(exc.value)
    assert "Team names" in message and "letter case" in message
    assert "Alpha" not in message  # ids only


@pytest.mark.parametrize("minutes", [0, 1441])
def test_upgrade_stops_on_a_time_entry_outside_the_range(migration_app, minutes):
    upgrade(revision=BEFORE)
    _seed_before(minutes=minutes)

    with pytest.raises((Exception, SystemExit)) as exc:
        upgrade()

    assert "minutes outside 1 to 1440" in _messages(exc.value)


def test_upgrade_lowercases_a_stray_identifier_before_adding_the_check(migration_app):
    upgrade(revision=BEFORE)
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (email, username, password_hash, full_name, role, is_active, token_version,"
                " created_at, updated_at) VALUES ('x@example.com', 'Mixed', 'x', 'M', 'developer', :a, 0, :n, :n)"
            ),
            {"a": True, "n": "2026-01-01 00:00:00"},
        )
        # Written by an old instance after the index existed would be refused; a row from before it is not.
        conn.execute(text("DROP INDEX IF EXISTS ix_users_username_lower"))

    upgrade()

    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT username FROM users")).scalar_one() == "mixed"


def test_the_migration_round_trips(migration_app):
    upgrade()
    downgrade(revision=BEFORE)
    assert "ix_teams_name_lower" not in _index_names("teams")
    upgrade()


def test_the_database_rejects_what_the_migration_constrains(migration_app):
    upgrade()
    with pytest.raises(IntegrityError):
        with db.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (email, username, password_hash, full_name, role, is_active, token_version,"
                    " created_at, updated_at) VALUES ('A@x.com', 'a', 'x', 'M', 'developer', :a, 0, :n, :n)"
                ),
                {"a": True, "n": "2026-01-01 00:00:00"},
            )


def test_a_task_and_a_user_delete_clear_their_watcher_rows(migration_app):
    """A bulk delete (no ORM cascade) used to hit the foreign key."""
    if not _on_postgres():
        pytest.skip("foreign keys are not enforced on SQLite")
    upgrade()
    team, user = Team(name="T"), _user()
    db.session.add_all([team, user])
    db.session.flush()
    task = _task(user, team)
    watcher = _user("watcher")
    db.session.add(watcher)
    db.session.flush()
    task.watchers.append(watcher)
    db.session.commit()
    task_id, watcher_id = task.id, watcher.id

    db.session.execute(text("DELETE FROM users WHERE id = :i"), {"i": watcher_id})
    assert db.session.execute(text("SELECT count(*) FROM task_watchers")).scalar_one() == 0
    db.session.rollback()
    db.session.execute(text("DELETE FROM time_entries"))
    db.session.execute(text("DELETE FROM tasks WHERE id = :i"), {"i": task_id})
    db.session.commit()
    assert db.session.execute(text("SELECT count(*) FROM task_watchers")).scalar_one() == 0
