"""The live burndown is bounded: a window of at most 30 days, a rate limit on any window but the cached default, and
a computation that sorts the timestamps once instead of scanning every task for every day."""

import random
from datetime import timedelta

import pytest

from src import create_app
from src.config import TestingConfig
from src.extensions import db, limiter
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.types import utcnow
from src.models.user import User
from src.services import analytics


def test_the_longest_window_is_30_days():
    assert analytics.BURNDOWN_MAX_DAYS == 30


@pytest.fixture
def manager_world(monkeypatch):
    """An app with rate limiting on and a manager with a team, the live window allowed 3 requests an hour."""
    monkeypatch.setattr(TestingConfig, "RATELIMIT_ENABLED", True)
    monkeypatch.setattr(TestingConfig, "RATELIMIT_STORAGE_URI", "memory://")
    app = create_app("testing")
    app.config["BURNDOWN_LIVE_RATE_LIMIT"] = "3 per hour"
    limiter.reset()
    with app.app_context():
        db.create_all()
        team = Team(name="Alpha")
        db.session.add(team)
        db.session.flush()
        manager = User(email="m@x.com", username="mgr", full_name="M", role="manager", team_id=team.id)
        manager.set_password("password123")
        db.session.add(manager)
        db.session.commit()
        client = app.test_client()
        token = client.post("/api/v1/auth/login", json={"username": "mgr", "password": "password123"}).json[
            "access_token"
        ]
        yield client, {"Authorization": f"Bearer {token}"}
        db.session.remove()
        db.drop_all()


def _codes(client, headers, query, times):
    return [client.get(f"/api/v1/analytics/burndown{query}", headers=headers).status_code for _ in range(times)]


def test_a_window_other_than_the_default_is_rate_limited(manager_world):
    client, headers = manager_world
    codes = _codes(client, headers, "?days=7", 4)
    assert codes[:3] == [200, 200, 200] and codes[3] == 429


def test_the_default_window_is_not_counted_against_the_limit(manager_world):
    client, headers = manager_world
    assert _codes(client, headers, "", 6) == [200] * 6
    assert _codes(client, headers, f"?days={analytics.BURNDOWN_DEFAULT_DAYS}", 6) == [200] * 6
    # and it does not spend the live budget either
    assert _codes(client, headers, "?days=7", 3) == [200, 200, 200]


def test_an_invalid_window_is_refused_without_costing_a_live_request(manager_world):
    client, headers = manager_world
    assert _codes(client, headers, "?days=31", 5) == [400] * 5
    assert _codes(client, headers, "?days=7", 3) == [200, 200, 200]


def test_the_limit_is_configurable_and_checked_at_startup(monkeypatch):
    monkeypatch.setenv("BURNDOWN_LIVE_RATE_LIMIT", "never")
    with pytest.raises(RuntimeError, match="BURNDOWN_LIVE_RATE_LIMIT is not a valid rate limit"):
        create_app("testing")
    monkeypatch.delenv("BURNDOWN_LIVE_RATE_LIMIT")
    assert create_app("testing").config["BURNDOWN_LIVE_RATE_LIMIT"] == "20 per hour"


# ── the computation ────────────────────────────────────────────────────────────────────────────────────


def _reference(rows, days):
    """The straightforward O(days x tasks) definition the service used to compute."""
    today = utcnow().date()
    start = today - timedelta(days=days - 1)
    series = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        cutoff = utcnow().replace(
            year=day.year, month=day.month, day=day.day, hour=23, minute=59, second=59, microsecond=999999
        )
        created = sum(1 for c, _ in rows if c <= cutoff)
        completed = sum(1 for _, d in rows if d and d <= cutoff)
        series.append(
            {
                "date": day.isoformat(),
                "created_count": created,
                "completed_count": completed,
                "open_count": created - completed,
            }
        )
    return series


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_series_equals_the_definition_on_random_data(app, seed):
    rng = random.Random(seed)
    with app.app_context():
        team = Team(name="T")
        user = User(email="u@x.com", username="u", full_name="U", password_hash="x")
        db.session.add_all([team, user])
        db.session.flush()
        project = Project(name="p", team_id=team.id)
        db.session.add(project)
        db.session.flush()
        now = utcnow()
        rows = []
        for i in range(60):
            created = now - timedelta(days=rng.uniform(0, 40), seconds=rng.randint(0, 86400))
            completed = created + timedelta(days=rng.uniform(0, 20)) if rng.random() < 0.5 else None
            if completed and completed > now:
                completed = now
            db.session.add(
                Task(
                    title=f"t{i}", project_id=project.id, creator_id=user.id, created_at=created, completed_at=completed
                )
            )
            rows.append((created, completed))
        db.session.commit()

        for days in (1, 14, 30):
            assert analytics._compute_burndown(team.id, days)["series"] == _reference(rows, days)


def test_the_burndown_makes_two_bisect_lookups_per_day_whatever_the_task_count(app, monkeypatch):
    """The day lookups use bisect (two per day), not a scan of the tasks for every day: counted via bisect_right."""
    with app.app_context():
        team = Team(name="T")
        user = User(email="u@x.com", username="u", full_name="U", password_hash="x")
        db.session.add_all([team, user])
        db.session.flush()
        project = Project(name="p", team_id=team.id)
        db.session.add(project)
        db.session.flush()
        for i in range(200):
            db.session.add(Task(title=f"t{i}", project_id=project.id, creator_id=user.id))
        db.session.commit()

        calls = {"n": 0}
        original = analytics.bisect_right

        def counting(a, x):
            calls["n"] += 1
            return original(a, x)

        monkeypatch.setattr(analytics, "bisect_right", counting)
        analytics._compute_burndown(team.id, 30)

    # two lookups per day, independent of the number of tasks
    assert calls["n"] == 2 * 30
