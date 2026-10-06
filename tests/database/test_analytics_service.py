"""G5: the workload and cycle-time analytics services — computation, and the
cache-first/live-fallback behaviour."""

from datetime import timedelta

import pytest

from src import extensions
from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.types import utcnow
from src.models.user import User
from src.services import analytics
from src.services.cache_service import CacheService


def _wipe_cache(*team_ids):
    """The Redis cache DB is shared across tests and not reset with the SQL database, so a
    leftover key from an earlier test (a fresh SQLite table typically hands out the same small
    ids again) would otherwise be read as this test's data."""
    if team_ids:
        extensions.redis_client.delete(
            *[f"analytics:workload:team:{team_id}" for team_id in team_ids],
            *[f"analytics:cycle_time:team:{team_id}" for team_id in team_ids],
            *[f"analytics:burndown:team:{team_id}" for team_id in team_ids],
        )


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


@pytest.fixture
def team_with_completed_tasks(app):
    with app.app_context():
        team = Team(name="Cycle Time Team")
        db.session.add(team)
        db.session.commit()
        _wipe_cache(team.id)
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        owner = User(email="owner@x.com", username="ctowner", full_name="Owner", team_id=team.id)
        owner.set_password("password123")
        db.session.add(owner)
        db.session.commit()

        now = utcnow()
        done_a = Task(title="Done fast", project_id=project.id, creator_id=owner.id, status="done")
        done_b = Task(title="Done slow", project_id=project.id, creator_id=owner.id, status="done")
        still_open = Task(title="Still open", project_id=project.id, creator_id=owner.id, status="todo")
        db.session.add_all([done_a, done_b, still_open])
        db.session.commit()

        # created_at/completed_at are set after insert: the model's default/onupdate would
        # otherwise stamp "now" for both, making every duration zero.
        done_a.created_at, done_a.completed_at = now - timedelta(hours=10), now
        done_b.created_at, done_b.completed_at = now - timedelta(hours=30), now
        db.session.commit()

        yield {"team_id": team.id}
        _wipe_cache(team.id)


def test_compute_cycle_time_averages_only_done_tasks_with_a_completed_at(app, team_with_completed_tasks):
    with app.app_context():
        snapshot = analytics._compute_cycle_time(team_with_completed_tasks["team_id"])

    assert snapshot["completed_tasks"] == 2  # not the still-open task
    assert snapshot["average_hours"] == 20.0  # (10 + 30) / 2
    assert snapshot["median_hours"] == 20.0


def test_compute_cycle_time_with_no_completed_tasks_is_all_none(app):
    with app.app_context():
        team = Team(name="No Completions Team")
        db.session.add(team)
        db.session.commit()
        snapshot = analytics._compute_cycle_time(team.id)

    assert snapshot == {"team_id": team.id, "completed_tasks": 0, "average_hours": None, "median_hours": None}


def test_a_done_task_without_a_completed_at_is_excluded(app):
    with app.app_context():
        team = Team(name="No Stamp Team")
        db.session.add(team)
        db.session.commit()
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        owner = User(email="o2@x.com", username="o2", full_name="O", team_id=team.id)
        owner.set_password("password123")
        db.session.add(owner)
        db.session.commit()
        db.session.add(Task(title="Done no stamp", project_id=project.id, creator_id=owner.id, status="done"))
        db.session.commit()

        snapshot = analytics._compute_cycle_time(team.id)

    assert snapshot["completed_tasks"] == 0


def test_cycle_time_for_team_falls_back_to_live_computation_on_a_cache_miss(app, team_with_completed_tasks):
    with app.app_context():
        result = analytics.cycle_time_for_team(team_with_completed_tasks["team_id"])

    assert result["completed_tasks"] == 2


def test_refresh_all_teams_also_caches_cycle_time(app, team_with_completed_tasks):
    team_id = team_with_completed_tasks["team_id"]
    with app.app_context():
        analytics.refresh_all_teams()

        # Mark the still-open-task-free snapshot stale by adding a new completed task after
        # the cache was populated, same proof-of-caching technique as the workload test above.
        from src.models.project import Project as ProjectModel

        project = ProjectModel.query.filter_by(team_id=team_id).first()
        owner = User.query.filter_by(username="ctowner").first()
        now = utcnow()
        extra = Task(title="Extra done", project_id=project.id, creator_id=owner.id, status="done")
        db.session.add(extra)
        db.session.commit()
        extra.created_at, extra.completed_at = now - timedelta(hours=2), now
        db.session.commit()

        cached = analytics.cycle_time_for_team(team_id)
        live = analytics._compute_cycle_time(team_id)

    assert cached["completed_tasks"] == 2  # the stale cached snapshot
    assert live["completed_tasks"] == 3  # what a live computation now sees


@pytest.fixture
def team_with_a_burndown_history(app):
    with app.app_context():
        team = Team(name="Burndown Team")
        db.session.add(team)
        db.session.commit()
        _wipe_cache(team.id)
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        owner = User(email="bd@x.com", username="bdowner", full_name="Owner", team_id=team.id)
        owner.set_password("password123")
        db.session.add(owner)
        db.session.commit()

        now = utcnow()
        old_open = Task(title="Old, still open", project_id=project.id, creator_id=owner.id, status="todo")
        old_done = Task(title="Old, now done", project_id=project.id, creator_id=owner.id, status="done")
        new_open = Task(title="New, still open", project_id=project.id, creator_id=owner.id, status="todo")
        db.session.add_all([old_open, old_done, new_open])
        db.session.commit()

        # Backdate: both "old" tasks existed 5 days ago; old_done was completed 2 days ago;
        # new_open was only created yesterday, so it must not count on day -5 or -3.
        old_open.created_at = now - timedelta(days=5)
        old_done.created_at, old_done.completed_at = now - timedelta(days=5), now - timedelta(days=2)
        new_open.created_at = now - timedelta(days=1)
        db.session.commit()

        yield {"team_id": team.id}
        _wipe_cache(team.id)


def test_compute_burndown_series_has_one_entry_per_day(app, team_with_a_burndown_history):
    with app.app_context():
        snapshot = analytics._compute_burndown(team_with_a_burndown_history["team_id"], days=7)

    assert snapshot["days"] == 7
    assert len(snapshot["series"]) == 7
    assert snapshot["series"][-1]["date"] == utcnow().date().isoformat()  # today is the last entry


def test_compute_burndown_counts_only_what_existed_by_that_day(app, team_with_a_burndown_history):
    with app.app_context():
        snapshot = analytics._compute_burndown(team_with_a_burndown_history["team_id"], days=7)

    by_date = {entry["date"]: entry for entry in snapshot["series"]}
    five_days_ago = (utcnow().date() - timedelta(days=5)).isoformat()
    three_days_ago = (utcnow().date() - timedelta(days=3)).isoformat()
    today = utcnow().date().isoformat()

    # Day -5: both old tasks exist, neither done yet -- 2 created, 0 completed, 2 open.
    assert by_date[five_days_ago] == {
        "date": five_days_ago,
        "created_count": 2,
        "completed_count": 0,
        "open_count": 2,
    }
    # Day -3: still only the 2 old tasks (new_open does not exist yet), still neither done.
    assert by_date[three_days_ago]["created_count"] == 2
    assert by_date[three_days_ago]["completed_count"] == 0
    # Today: all 3 tasks exist, old_done is done -- 3 created, 1 completed, 2 open.
    assert by_date[today] == {"date": today, "created_count": 3, "completed_count": 1, "open_count": 2}


def test_burndown_for_team_falls_back_to_live_computation_on_a_cache_miss(app, team_with_a_burndown_history):
    with app.app_context():
        result = analytics.burndown_for_team(team_with_a_burndown_history["team_id"])

    assert result["days"] == analytics.BURNDOWN_DEFAULT_DAYS
    assert len(result["series"]) == analytics.BURNDOWN_DEFAULT_DAYS


def test_burndown_for_team_with_a_non_default_window_is_never_cached(app, team_with_a_burndown_history):
    team_id = team_with_a_burndown_history["team_id"]
    with app.app_context():
        analytics.refresh_all_teams()  # populates the default-window cache only

        project = Project.query.filter_by(team_id=team_id).first()
        owner = User.query.filter_by(username="bdowner").first()
        db.session.add(Task(title="Extra", project_id=project.id, creator_id=owner.id, status="todo"))
        db.session.commit()

        # A 7-day window was never cached, so this must recompute and see the new task.
        live = analytics.burndown_for_team(team_id, days=7)

    assert live["series"][-1]["created_count"] == 4


def test_refresh_all_teams_also_caches_burndown(app, team_with_a_burndown_history):
    team_id = team_with_a_burndown_history["team_id"]
    with app.app_context():
        analytics.refresh_all_teams()

        project = Project.query.filter_by(team_id=team_id).first()
        owner = User.query.filter_by(username="bdowner").first()
        db.session.add(Task(title="Extra", project_id=project.id, creator_id=owner.id, status="todo"))
        db.session.commit()

        cached = analytics.burndown_for_team(team_id)
        live = analytics._compute_burndown(team_id)

    assert cached["series"][-1]["created_count"] == 3  # the stale cached snapshot
    assert live["series"][-1]["created_count"] == 4  # what a live computation now sees


def test_a_cached_burndown_that_ends_yesterday_is_not_served(app, team_with_a_burndown_history):
    team_id = team_with_a_burndown_history["team_id"]
    with app.app_context():
        analytics.refresh_all_teams()
        cached = CacheService.get(f"{analytics.BURNDOWN_CACHE_KEY_PREFIX}{team_id}")
        # Simulate a snapshot written before UTC midnight: its last entry is yesterday.
        cached["series"][-1]["date"] = (utcnow().date() - timedelta(days=1)).isoformat()
        CacheService.set(f"{analytics.BURNDOWN_CACHE_KEY_PREFIX}{team_id}", cached, 600)

        served = analytics.burndown_for_team(team_id)

    assert served["series"][-1]["date"] == utcnow().date().isoformat()


@pytest.mark.parametrize("bad", [{}, {"series": []}, {"series": "x"}, {"series": [{}]}, [], "text", 5])
def test_a_cached_burndown_of_another_shape_is_a_miss_not_a_500(app, team_with_a_burndown_history, bad):
    team_id = team_with_a_burndown_history["team_id"]
    with app.app_context():
        CacheService.set(f"{analytics.BURNDOWN_CACHE_KEY_PREFIX}{team_id}", bad, 600)

        served = analytics.burndown_for_team(team_id)

    assert len(served["series"]) == analytics.BURNDOWN_DEFAULT_DAYS  # recomputed live
