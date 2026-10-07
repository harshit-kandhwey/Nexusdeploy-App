"""
D13: every timestamp is an aware UTC datetime in Python, a timestamptz on PostgreSQL, and carries
an offset in the API. Naive datetimes (datetime.utcnow) are gone.
"""

import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from conftest import reset_schema
from flask_migrate import downgrade, upgrade
from sqlalchemy import text
from sqlalchemy.types import DateTime

from src import create_app
from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.types import UTCDateTime, utcnow
from src.models.user import User

ON_POSTGRES = os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql")
needs_postgres = pytest.mark.skipif(not ON_POSTGRES, reason="needs PostgreSQL")
SRC = Path(__file__).resolve().parents[2] / "src"

# ── the type ─────────────────────────────────────────────────────────────────


def test_utcnow_is_aware_utc():
    now = utcnow()

    assert now.tzinfo is not None and now.utcoffset() == timedelta(0)


def _stored_due_date(app, due_date):
    """Write a task with this due date, read it back through a fresh session."""
    from src.models.team import Team

    with app.app_context():
        team = Team(name="T")
        db.session.add(team)
        db.session.flush()
        owner = User(email="o@x.com", username="owner", full_name="O", team_id=team.id)
        owner.set_password("password123")
        db.session.add(owner)
        db.session.flush()
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.flush()
        task = Task(title="T", project_id=project.id, creator_id=owner.id, due_date=due_date)
        db.session.add(task)
        db.session.commit()
        db.session.expire_all()
        return db.session.get(Task, task.id).due_date


def test_a_naive_value_is_taken_to_be_utc_and_comes_back_aware(app):
    assert _stored_due_date(app, datetime(2026, 1, 31, 14, 30)) == datetime(2026, 1, 31, 14, 30, tzinfo=timezone.utc)


def test_an_aware_value_in_another_zone_is_stored_as_utc(app):
    ist = timezone(timedelta(hours=5, minutes=30))

    stored = _stored_due_date(app, datetime(2026, 1, 31, 14, 30, tzinfo=ist))

    assert stored == datetime(2026, 1, 31, 9, 0, tzinfo=timezone.utc)
    assert stored.utcoffset() == timedelta(0)


def test_every_timestamp_column_uses_the_utc_type():
    from src import models  # noqa: F401  (register every model)

    naive = [
        f"{table.name}.{column.name}"
        for table in db.metadata.tables.values()
        for column in table.columns
        if isinstance(column.type, DateTime) and not isinstance(column.type, UTCDateTime)
    ]
    aware = [
        f"{table.name}.{column.name}"
        for table in db.metadata.tables.values()
        for column in table.columns
        if isinstance(column.type, UTCDateTime)
    ]

    assert naive == []
    # +3 for api_keys.created_at/last_used_at/revoked_at (G6), +1 time_entries.created_at (G4),
    # +1 api_keys.expires_at, +2 pending_deletions.created_at/next_attempt_at
    assert len(aware) == 24


def test_the_naive_clock_is_not_used_anywhere():
    offenders = [
        f"{path.relative_to(SRC.parent)}:{n}"
        for path in sorted(SRC.rglob("*.py"))
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(r"datetime\.(utcnow|now\(\))|utcfromtimestamp", line)
    ]

    assert offenders == []


# ── the API ──────────────────────────────────────────────────────────────────


@pytest.fixture
def world(app, client, admin_headers):
    with app.app_context():
        admin = User.query.filter_by(username="adminuser").first()
        project = Project(name="P", team_id=admin.team_id)
        db.session.add(project)
        db.session.commit()
        return {"project": project.id, "h": admin_headers}


def _create(client, w, **extra):
    return client.post("/api/v1/tasks", headers=w["h"], json={"title": "T", "project_id": w["project"], **extra})


def test_api_timestamps_carry_an_offset(client, world):
    body = _create(client, world).json

    assert re.search(r"\+00:00$", body["created_at"]) and re.search(r"\+00:00$", body["updated_at"])


@pytest.mark.parametrize(
    "sent,expected",
    [
        ("2026-01-31T14:30:00", "2026-01-31T14:30:00+00:00"),
        ("2026-01-31T14:30:00Z", "2026-01-31T14:30:00+00:00"),
        ("2026-01-31T14:30:00+05:30", "2026-01-31T09:00:00+00:00"),
        ("2026-01-31T14:30:00-08:00", "2026-01-31T22:30:00+00:00"),
    ],
)
def test_due_date_is_read_as_utc_and_returned_in_utc(client, world, sent, expected):
    r = _create(client, world, due_date=sent)

    assert r.status_code == 201 and r.json["due_date"] == expected


def test_completing_a_task_records_an_aware_time(client, world):
    task_id = _create(client, world).json["id"]
    client.put(f"/api/v1/tasks/{task_id}", headers=world["h"], json={"status": "in_progress"})
    client.put(f"/api/v1/tasks/{task_id}", headers=world["h"], json={"status": "in_review"})

    r = client.put(f"/api/v1/tasks/{task_id}", headers=world["h"], json={"status": "done"})

    assert r.status_code == 200 and r.json["completed_at"].endswith("+00:00")


def test_an_unparseable_due_date_is_still_a_400(client, world):
    assert _create(client, world, due_date="tomorrow").status_code == 400


# ── PostgreSQL: the migration ────────────────────────────────────────────────

BEFORE = "e7a3b1c94d05"
COLUMNS = 14


@pytest.fixture
def migrating_app():
    app = create_app("testing")
    with app.app_context():
        reset_schema()
        upgrade(revision=BEFORE)
        yield app
        reset_schema()
        db.engine.dispose()


def _column_types():
    rows = db.session.execute(
        text(
            "SELECT data_type FROM information_schema.columns WHERE table_schema = 'public' AND"
            " ((table_name, column_name) IN (('attachments','created_at'),('audit_logs','created_at'),"
            "('comments','created_at'),('comments','updated_at'),('projects','created_at'),"
            "('projects','updated_at'),('tasks','due_date'),('tasks','created_at'),('tasks','updated_at'),"
            "('tasks','completed_at'),('teams','created_at'),('teams','updated_at'),"
            "('users','created_at'),('users','updated_at')))"
        )
    ).scalars()
    return list(rows)


@needs_postgres
def test_the_migration_turns_every_column_into_timestamptz_and_back(migrating_app):
    assert set(_column_types()) == {"timestamp without time zone"}

    upgrade()
    assert _column_types() == ["timestamp with time zone"] * COLUMNS

    downgrade(revision=BEFORE)
    assert set(_column_types()) == {"timestamp without time zone"}


@needs_postgres
def test_existing_values_keep_their_moment_whatever_the_server_zone(migrating_app):
    """The stored values are UTC wall-clock times; the conversion must not shift them, even on a
    server whose default time zone is not UTC (the migration runs on its own connection, so the
    zone is set on the database, which every new connection inherits)."""
    database = db.session.execute(text("SELECT current_database()")).scalar()
    db.session.execute(
        text(
            "INSERT INTO users (username, email, password_hash, role, is_active, token_version, created_at)"
            " VALUES ('a', 'a@x.com', 'x', 'developer', :on, 0, '2026-01-31 14:30:00')"
        ),
        {"on": True},
    )
    db.session.commit()
    db.session.remove()
    admin = db.engine.raw_connection()
    try:
        admin.cursor().execute(f"ALTER DATABASE \"{database}\" SET TimeZone TO 'Asia/Kolkata'")
        admin.commit()
        db.engine.dispose()  # new connections pick the setting up

        upgrade()

        moment = db.session.execute(text("SELECT created_at FROM users WHERE username = 'a'")).scalar()
        assert moment == datetime(2026, 1, 31, 14, 30, tzinfo=timezone.utc)
    finally:
        db.session.remove()
        admin.cursor().execute(f'ALTER DATABASE "{database}" RESET TimeZone')
        admin.commit()
        admin.close()
        db.engine.dispose()


# ── parse_datetime ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "value,expected",
    [
        ("2026-01-31T14:30:00", datetime(2026, 1, 31, 14, 30, tzinfo=timezone.utc)),
        ("2026-01-31T14:30:00Z", datetime(2026, 1, 31, 14, 30, tzinfo=timezone.utc)),
        ("2026-01-31T14:30:00+05:30", datetime(2026, 1, 31, 9, 0, tzinfo=timezone.utc)),
        ("2026-01-31", datetime(2026, 1, 31, 0, 0, tzinfo=timezone.utc)),
    ],
)
def test_parse_datetime_returns_aware_utc(value, expected):
    from src.utils.validation import parse_datetime

    parsed = parse_datetime(value, "due_date")

    assert parsed == expected and parsed.utcoffset() == timedelta(0)
