"""
G5: workload and cycle-time analytics, per team.

Both are cached in Redis and refreshed on a schedule by beat (tasks.refresh_workload_analytics),
so a request is a cache read, not a live aggregate query, under normal load. A cache miss
(nothing cached yet, or a Redis outage — CacheService.get() already fails open and returns None)
falls back to computing it live in the request: slower, but correct, never a 500.

Burndown (the remaining metric G5 names) is not implemented yet — it needs a time series, a
different shape of aggregation from the other two, and is left as follow-up rather than folded
into one commit.
"""

import statistics
from collections import defaultdict

from ..extensions import db
from ..models.project import Project
from ..models.task import Task
from ..models.team import Team
from ..services.cache_service import CacheService

CACHE_KEY_PREFIX = "analytics:workload:team:"
CYCLE_TIME_CACHE_KEY_PREFIX = "analytics:cycle_time:team:"
CACHE_TTL_SECONDS = 3600


def _compute_workload(team_id):
    tasks = Task.query.join(Project, Task.project_id == Project.id).filter(Project.team_id == team_id).all()

    by_status = defaultdict(int)
    by_assignee = defaultdict(lambda: defaultdict(int))
    for task in tasks:
        by_status[task.status] += 1
        by_assignee[str(task.assignee_id)][task.status] += 1

    return {
        "team_id": team_id,
        "total_tasks": len(tasks),
        "by_status": dict(by_status),
        "by_assignee": {assignee_id: dict(counts) for assignee_id, counts in by_assignee.items()},
    }


def workload_for_team(team_id):
    """The cached workload snapshot for team_id, or a live computation on a cache miss."""
    cached = CacheService.get(f"{CACHE_KEY_PREFIX}{team_id}")
    if cached is not None:
        return cached
    return _compute_workload(team_id)


def _compute_cycle_time(team_id):
    """Hours from creation to completion, for the team's done tasks that have a completed_at.
    A task marked done without a stamped completed_at (a direct database write, not through the
    API) is excluded rather than guessed at."""
    tasks = (
        Task.query.join(Project, Task.project_id == Project.id)
        .filter(Project.team_id == team_id, Task.status == "done", Task.completed_at.isnot(None))
        .all()
    )
    durations_hours = [(task.completed_at - task.created_at).total_seconds() / 3600 for task in tasks]

    if not durations_hours:
        return {"team_id": team_id, "completed_tasks": 0, "average_hours": None, "median_hours": None}

    return {
        "team_id": team_id,
        "completed_tasks": len(durations_hours),
        "average_hours": round(sum(durations_hours) / len(durations_hours), 2),
        # The median is less skewed by one long-stalled task than the average, and is the more
        # commonly quoted cycle-time figure for that reason.
        "median_hours": round(statistics.median(durations_hours), 2),
    }


def cycle_time_for_team(team_id):
    """The cached cycle-time snapshot for team_id, or a live computation on a cache miss."""
    cached = CacheService.get(f"{CYCLE_TIME_CACHE_KEY_PREFIX}{team_id}")
    if cached is not None:
        return cached
    return _compute_cycle_time(team_id)


def refresh_all_teams():
    """Recompute and cache every team's workload and cycle-time snapshots. Called by beat;
    returns the number of teams refreshed."""
    team_ids = [row[0] for row in db.session.query(Team.id).all()]
    for team_id in team_ids:
        CacheService.set(f"{CACHE_KEY_PREFIX}{team_id}", _compute_workload(team_id), expiration=CACHE_TTL_SECONDS)
        CacheService.set(
            f"{CYCLE_TIME_CACHE_KEY_PREFIX}{team_id}", _compute_cycle_time(team_id), expiration=CACHE_TTL_SECONDS
        )
    return len(team_ids)
