"""G5: the workload analytics service — computation, and the cache-first/live-fallback behaviour."""

import pytest

from src import extensions
from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User
from src.services import analytics


def _wipe_cache(*team_ids):
    """The Redis cache DB is shared across tests and not reset with the SQL database, so a
    leftover key from an earlier test (a fresh SQLite table typically hands out the same small
    ids again) would otherwise be read as this test's data."""
    if team_ids:
        extensions.redis_client.delete(*[f"analytics:workload:team:{team_id}" for team_id in team_ids])


@pytest.fixture
def team_with_tasks(app):
    with app.app_context():
        team = Team(name="Workload Team")
        db.session.add(team)
        db.session.commit()
        _wipe_cache(team.id)
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        alice = User(email="alice@x.com", username="alice", full_name="Alice", team_id=team.id)
        alice.set_password("password123")
        bob = User(email="bob@x.com", username="bob", full_name="Bob", team_id=team.id)
        bob.set_password("password123")
        db.session.add_all([alice, bob])
        db.session.commit()
        db.session.add_all(
            [
                Task(title="T1", project_id=project.id, creator_id=alice.id, assignee_id=alice.id, status="todo"),
                Task(title="T2", project_id=project.id, creator_id=alice.id, assignee_id=alice.id, status="done"),
                Task(title="T3", project_id=project.id, creator_id=alice.id, assignee_id=bob.id, status="todo"),
                Task(title="T4", project_id=project.id, creator_id=alice.id, status="in_progress"),  # unassigned
            ]
        )
        db.session.commit()
        yield {"team_id": team.id, "alice_id": alice.id, "bob_id": bob.id}
        _wipe_cache(team.id)


def test_compute_workload_counts_by_status_and_assignee(app, team_with_tasks):
    with app.app_context():
        snapshot = analytics._compute_workload(team_with_tasks["team_id"])

    assert snapshot["team_id"] == team_with_tasks["team_id"]
    assert snapshot["total_tasks"] == 4
    assert snapshot["by_status"] == {"todo": 2, "done": 1, "in_progress": 1}
    assert snapshot["by_assignee"][str(team_with_tasks["alice_id"])] == {"todo": 1, "done": 1}
    assert snapshot["by_assignee"][str(team_with_tasks["bob_id"])] == {"todo": 1}
    assert snapshot["by_assignee"]["None"] == {"in_progress": 1}


def test_a_team_with_no_tasks_has_a_zeroed_snapshot(app):
    with app.app_context():
        team = Team(name="Empty Team")
        db.session.add(team)
        db.session.commit()
        snapshot = analytics._compute_workload(team.id)

    assert snapshot == {"team_id": team.id, "total_tasks": 0, "by_status": {}, "by_assignee": {}}


def test_workload_for_team_falls_back_to_live_computation_on_a_cache_miss(app, team_with_tasks):
    with app.app_context():
        result = analytics.workload_for_team(team_with_tasks["team_id"])

    assert result["total_tasks"] == 4


def test_refresh_all_teams_caches_a_snapshot_that_workload_for_team_then_serves(app, team_with_tasks):
    team_id = team_with_tasks["team_id"]
    with app.app_context():
        analytics.refresh_all_teams()

        # Change the underlying data after the cache was populated: if workload_for_team
        # still reports the old count, it proves the cache — not a lucky recomputation — served it.
        project = Project(name="P2", team_id=team_id)
        db.session.add(project)
        db.session.commit()
        db.session.add(Task(title="T5", project_id=project.id, creator_id=team_with_tasks["alice_id"], status="todo"))
        db.session.commit()

        cached = analytics.workload_for_team(team_id)
        live = analytics._compute_workload(team_id)

    assert cached["total_tasks"] == 4  # the stale cached snapshot
    assert live["total_tasks"] == 5  # what a live computation now sees


def test_refresh_all_teams_returns_the_number_of_teams_refreshed(app, team_with_tasks):
    with app.app_context():
        count = analytics.refresh_all_teams()

    assert count >= 1
