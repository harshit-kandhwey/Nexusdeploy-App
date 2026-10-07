"""G5: GET /analytics/workload and GET /analytics/cycle-time — staff-only, team-scoped like the
rest of the API."""

import pytest

from src import extensions
from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User


def _wipe_cache(*team_ids):
    """
    The Redis cache DB is shared across tests and not reset with the SQL database, so a leftover
    "analytics:*:team:<id>" from an earlier test (a fresh SQLite table typically hands out the
    same small ids again) would otherwise be read as this test's data.
    """
    if team_ids:
        extensions.redis_client.delete(
            *[f"analytics:workload:team:{team_id}" for team_id in team_ids],
            *[f"analytics:cycle_time:team:{team_id}" for team_id in team_ids],
            *[f"analytics:burndown:team:{team_id}" for team_id in team_ids],
        )


@pytest.fixture
def world(app, client):
    with app.app_context():
        team_a, team_b = Team(name="Alpha"), Team(name="Beta")
        db.session.add_all([team_a, team_b])
        db.session.commit()
        _wipe_cache(team_a.id, team_b.id)

        dev = User(email="dev@x.com", username="dev", full_name="Dev", role="developer", team_id=team_a.id)
        dev.set_password("password123")
        manager = User(email="mgr@x.com", username="mgr", full_name="Mgr", role="manager", team_id=team_a.id)
        manager.set_password("password123")
        admin = User(email="admin@x.com", username="admin", full_name="Admin", role="admin")
        admin.set_password("password123")
        db.session.add_all([dev, manager, admin])
        db.session.commit()

        project_a = Project(name="Alpha Project", team_id=team_a.id)
        db.session.add(project_a)
        db.session.commit()
        db.session.add(Task(title="T1", project_id=project_a.id, creator_id=dev.id, status="todo"))
        db.session.commit()

        ids = {"team_a": team_a.id, "team_b": team_b.id}

    def login(username):
        r = client.post("/api/v1/auth/login", json={"username": username, "password": "password123"})
        return {"Authorization": f"Bearer {r.json['access_token']}"}

    yield {"dev": login("dev"), "manager": login("mgr"), "admin": login("admin"), "ids": ids}
    _wipe_cache(ids["team_a"], ids["team_b"])


def test_developer_is_refused(client, world):
    r = client.get("/api/v1/analytics/workload", headers=world["dev"])
    assert r.status_code == 403


def test_manager_sees_their_own_team_by_default(client, world):
    r = client.get("/api/v1/analytics/workload", headers=world["manager"])
    assert r.status_code == 200 and r.json["team_id"] == world["ids"]["team_a"] and r.json["total_tasks"] == 1


def test_manager_cannot_view_another_teams_workload(client, world):
    r = client.get(f"/api/v1/analytics/workload?team_id={world['ids']['team_b']}", headers=world["manager"])
    assert r.status_code == 403


def test_admin_can_view_any_team(client, world):
    r = client.get(f"/api/v1/analytics/workload?team_id={world['ids']['team_b']}", headers=world["admin"])
    assert r.status_code == 200 and r.json["team_id"] == world["ids"]["team_b"] and r.json["total_tasks"] == 0


def test_admin_with_no_team_and_no_team_id_is_400(client, world):
    r = client.get("/api/v1/analytics/workload", headers=world["admin"])
    assert r.status_code == 400


def test_non_integer_team_id_is_400(client, world):
    r = client.get("/api/v1/analytics/workload?team_id=abc", headers=world["manager"])
    assert r.status_code == 400


# ── cycle-time ───────────────────────────────────────────────────────────────


def test_cycle_time_developer_is_refused(client, world):
    r = client.get("/api/v1/analytics/cycle-time", headers=world["dev"])
    assert r.status_code == 403


def test_cycle_time_manager_sees_their_own_team_with_no_completions_yet(client, world):
    r = client.get("/api/v1/analytics/cycle-time", headers=world["manager"])
    assert r.status_code == 200
    assert r.json["team_id"] == world["ids"]["team_a"] and r.json["completed_tasks"] == 0
    assert r.json["average_hours"] is None


def test_cycle_time_manager_cannot_view_another_teams(client, world):
    r = client.get(f"/api/v1/analytics/cycle-time?team_id={world['ids']['team_b']}", headers=world["manager"])
    assert r.status_code == 403


def test_cycle_time_admin_can_view_any_team(client, world):
    r = client.get(f"/api/v1/analytics/cycle-time?team_id={world['ids']['team_b']}", headers=world["admin"])
    assert r.status_code == 200 and r.json["team_id"] == world["ids"]["team_b"]


# ── burndown ─────────────────────────────────────────────────────────────────


def test_burndown_developer_is_refused(client, world):
    r = client.get("/api/v1/analytics/burndown", headers=world["dev"])
    assert r.status_code == 403


def test_burndown_manager_sees_their_own_team_by_default(client, world):
    r = client.get("/api/v1/analytics/burndown", headers=world["manager"])
    assert r.status_code == 200
    assert r.json["team_id"] == world["ids"]["team_a"]
    assert r.json["days"] == 14
    assert len(r.json["series"]) == 14


def test_burndown_manager_cannot_view_another_teams(client, world):
    r = client.get(f"/api/v1/analytics/burndown?team_id={world['ids']['team_b']}", headers=world["manager"])
    assert r.status_code == 403


def test_burndown_admin_can_view_any_team(client, world):
    r = client.get(f"/api/v1/analytics/burndown?team_id={world['ids']['team_b']}", headers=world["admin"])
    assert r.status_code == 200 and r.json["team_id"] == world["ids"]["team_b"]


def test_burndown_days_param_changes_the_series_length(client, world):
    r = client.get("/api/v1/analytics/burndown?days=7", headers=world["manager"])
    assert r.status_code == 200 and r.json["days"] == 7 and len(r.json["series"]) == 7


def test_burndown_days_zero_is_400(client, world):
    r = client.get("/api/v1/analytics/burndown?days=0", headers=world["manager"])
    assert r.status_code == 400


def test_burndown_days_over_the_max_is_400(client, world):
    r = client.get("/api/v1/analytics/burndown?days=31", headers=world["manager"])
    assert r.status_code == 400


def test_burndown_non_integer_days_is_400(client, world):
    r = client.get("/api/v1/analytics/burndown?days=abc", headers=world["manager"])
    assert r.status_code == 400


def test_admin_asking_for_a_missing_team_is_404_not_an_empty_snapshot(client, world):
    # Regression: an unknown team_id returned 200 with a zeroed snapshot, which was then cached.
    response = client.get("/api/v1/analytics/workload?team_id=987654", headers=world["admin"])

    assert response.status_code == 404
