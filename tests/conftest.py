import os
import sys
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from src import create_app
from src.config import TestingConfig
from src.extensions import db
from src.models.team import Team
from src.models.user import User

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def isolate_parallel_worker(worker):
    """
    Under pytest-xdist the workers share one Redis and one PostgreSQL server, and every test numbers its users
    from 1 and drops every table. So each worker takes its own Redis database and its own PostgreSQL database.
    SQLite is in memory and already private.
    """
    # 0 to 14: 15 is what a serial run uses, and what tests that name a Redis address use.
    TestingConfig.REDIS_URL = f"redis://localhost:6379/{int(worker[2:]) % 15}"
    url = os.environ.get("TEST_DATABASE_URL", "")
    if not url.startswith("postgresql"):
        return
    base = make_url(url)
    name = f"test_{worker}_{base.database}"  # still a disposable name, see is_disposable_test_database
    server = create_engine(base, isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        if not conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": name}).first():
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    server.dispose()
    own = base.set(database=name).render_as_string(hide_password=False)
    # Both: the config class has already read the variable, and test modules read it when they are imported.
    os.environ["TEST_DATABASE_URL"] = TestingConfig.SQLALCHEMY_DATABASE_URI = own


if os.environ.get("PYTEST_XDIST_WORKER"):
    isolate_parallel_worker(os.environ["PYTEST_XDIST_WORKER"])


def reset_schema():
    """Drop every table, including Alembic's version table.

    db.drop_all() only knows the models; a leftover alembic_version row makes a
    later upgrade() believe the schema is at head on a persistent (Postgres)
    test database, so the tables it should create never appear.
    """
    db.session.remove()
    db.drop_all()
    db.session.execute(text("DROP TABLE IF EXISTS alembic_version"))
    db.session.commit()
    db.session.remove()


def pytest_sessionstart(session):
    """
    CI sets REQUIRE_POSTGRES_TESTS=1. The tests that need row locks or other PostgreSQL behaviour skip themselves
    without a PostgreSQL TEST_DATABASE_URL, so a CI job that lost its database URL would still be green while
    running none of them. With the variable set, that is a refusal to start instead.
    """
    if os.environ.get("REQUIRE_POSTGRES_TESTS", "").strip().lower() not in ("1", "true"):
        return
    if not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"):
        raise pytest.UsageError(
            "REQUIRE_POSTGRES_TESTS is set but TEST_DATABASE_URL is not a PostgreSQL URL: the tests that need "
            "PostgreSQL would be skipped, not run"
        )


@pytest.fixture(autouse=True)
def fresh_digest_dedup():
    """
    The due-soon and overdue digests are sent once per user per day, and that record lives in the shared
    Redis for a week. Every test numbers its users from 1, so without this a digest sent by one test would
    suppress the next test's.
    """
    from datetime import datetime, timezone

    from src import extensions

    today = datetime.now(timezone.utc).date().isoformat()

    def clear():
        if extensions.redis_client is not None:
            try:
                # Every user id, not a fixed range: a test that creates many users must not leak keys either.
                keys = list(extensions.redis_client.scan_iter(f"notify_dedup:digest:*:*:{today}"))
                if keys:
                    extensions.redis_client.delete(*keys)
            except Exception:
                pass  # no Redis: nothing was recorded either

    clear()
    yield
    clear()


@pytest.fixture(autouse=True)
def fresh_shared_redis_keys():
    """
    The email throttles (ten minutes) and Idempotency-Key results (a day) live in the shared Redis, and outlive the
    run that wrote them; each test starts clean.
    """
    from src import extensions

    def clear():
        if extensions.redis_client is not None:
            try:
                keys = [
                    key
                    for pattern in ("register_email:*", "reset_email:*", "idempotency:*")
                    for key in extensions.redis_client.scan_iter(pattern)
                ]
                if keys:
                    extensions.redis_client.delete(*keys)
            except Exception:
                pass  # no Redis: nothing was recorded either

    clear()
    yield
    clear()


@pytest.fixture(autouse=True)
def account_email_queue():
    """
    Registering queues a verification email, which without this would put a real message on the
    developer's broker. Yields the two mocks so a test can assert on what was queued.
    """
    with (
        patch("src.tasks.email_tasks.send_verification_email.delay") as verification,
        patch("src.tasks.email_tasks.send_password_reset_email.delay") as reset,
        patch("src.tasks.email_tasks.send_registration_email.delay") as registration,
    ):
        yield {"verification": verification, "reset": reset, "registration": registration}


@pytest.fixture
def app():
    """Create and configure test app"""
    app = create_app("testing")

    with app.app_context():
        # A previous run killed mid-test leaves tables behind on Postgres.
        reset_schema()
        db.create_all()
        yield app
        reset_schema()
        # Each test builds its own app and engine; without this every test
        # leaves a pool of open connections and Postgres runs out of them
        # (max_connections is 100) partway through the suite.
        db.engine.dispose()


@pytest.fixture
def client(app):
    """Create test client"""
    return app.test_client()


@pytest.fixture
def auth_headers(client):
    """Create a developer user and return auth headers"""
    with client.application.app_context():
        team = Team(name="Test Team")
        db.session.add(team)
        db.session.commit()

        user = User(
            email="test@test.com",
            username="testuser",
            full_name="Test User",
            team_id=team.id,
        )
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()

    response = client.post("/api/v1/auth/login", json={"username": "testuser", "password": "password123"})
    token = response.json["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def admin_headers(client, auth_headers):
    """Create an admin user and return auth headers.
    Depends on auth_headers so the team already exists in the DB."""
    with client.application.app_context():
        team = Team.query.first()
        admin = User(
            email="admin@test.com",
            username="adminuser",
            full_name="Admin",
            role="admin",
            team_id=team.id,
        )
        admin.set_password("admin123")
        db.session.add(admin)
        db.session.commit()

    login = client.post("/api/v1/auth/login", json={"username": "adminuser", "password": "admin123"})
    return {"Authorization": f'Bearer {login.json["access_token"]}'}


@pytest.fixture
def manager_headers(client, auth_headers):
    """Create a manager user and return auth headers.
    Depends on auth_headers so the team already exists in the DB."""
    with client.application.app_context():
        team = Team.query.first()
        manager = User(
            email="manager@test.com",
            username="manageruser",
            full_name="Manager",
            role="manager",
            team_id=team.id,
        )
        manager.set_password("manager123")
        db.session.add(manager)
        db.session.commit()

    login = client.post("/api/v1/auth/login", json={"username": "manageruser", "password": "manager123"})
    return {"Authorization": f'Bearer {login.json["access_token"]}'}


@pytest.fixture
def production_redis(monkeypatch):
    """The Redis addresses production requires (ProductionConfig reads them at import and has no fallback)."""
    from src.config import ProductionConfig

    for name in ("REDIS_URL", "CELERY_BROKER_URL", "CELERY_RESULT_BACKEND"):
        monkeypatch.setattr(ProductionConfig, name, "redis://:pw@redis.internal:6379/0")


def complete_registration(client, email="alice@example.com", username="alice", password="password123", full_name=""):
    """
    Register an account the way a client now does: ask for the link, then use it with a password. The emailed
    token is built here instead of read from a mailbox. Returns the response of the confirmation (201 on success).
    """
    from src.services import account_tokens

    body = {"email": email, "username": username, "full_name": full_name}
    started = client.post("/api/v1/auth/register", json=body)
    assert started.status_code == 202, started.get_json()
    with client.application.app_context():
        name = full_name.strip() if isinstance(full_name, str) else full_name  # as the request schema trims it
        token = account_tokens.make_registration_token(email.strip().lower(), username.strip().lower(), name)
    return client.post("/api/v1/auth/register/confirm", json={"token": token, "password": password})
