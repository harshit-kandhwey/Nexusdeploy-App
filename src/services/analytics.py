"""
G5: workload, cycle-time and burndown analytics, per team.

All three are cached in Redis and refreshed on a schedule by beat (tasks.refresh_workload_analytics),
so a request is a cache read, not a live aggregate query, under normal load. A cache miss
(nothing cached yet, or a Redis outage — CacheService.get() already fails open and returns None)
falls back to computing it live in the request: slower, but correct, never a 500.
"""

import statistics
from bisect import bisect_right
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import func

from ..extensions import db
from ..models.project import Project
from ..models.task import Task
from ..models.team import Team
from ..models.types import utcnow
from ..services.cache_service import CacheService

CACHE_KEY_PREFIX = "analytics:workload:team:"
CYCLE_TIME_CACHE_KEY_PREFIX = "analytics:cycle_time:team:"
BURNDOWN_CACHE_KEY_PREFIX = "analytics:burndown:team:"
CACHE_TTL_SECONDS = 3600

# Only this window is beat-refreshed and cached; a caller-supplied `days` other than the
# default computes live (see burndown_for_team) rather than caching every possible window.
BURNDOWN_DEFAULT_DAYS = 14
# Every other window reads the team's tasks on each request, so it is short and rate limited
# (BURNDOWN_LIVE_RATE_LIMIT); a longer history is not served live.
BURNDOWN_MAX_DAYS = 30


def _compute_workload(team_id):
    # One grouped count in the database: a row per (assignee, status), not one row per task.
    rows = (
        db.session.query(Task.assignee_id, Task.status, func.count(Task.id))
        .join(Project, Task.project_id == Project.id)
        .filter(Project.team_id == team_id)
        .group_by(Task.assignee_id, Task.status)
        .all()
    )

    by_status = defaultdict(int)
    by_assignee = defaultdict(lambda: defaultdict(int))
    total = 0
    for assignee_id, status, count in rows:
        by_status[status] += count
        by_assignee[str(assignee_id)][status] += count
        total += count

    return {
        "team_id": team_id,
        "total_tasks": total,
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
    # Only the two timestamps are selected, not whole Task objects.
    rows = (
        db.session.query(Task.created_at, Task.completed_at)
        .join(Project, Task.project_id == Project.id)
        .filter(Project.team_id == team_id, Task.status == "done", Task.completed_at.isnot(None))
        .all()
    )
    durations_hours = [(completed - created).total_seconds() / 3600 for created, completed in rows]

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


def _compute_burndown(team_id, days=BURNDOWN_DEFAULT_DAYS):
    """
    A daily series over the last `days` days (oldest first, today last): for each day, how
    many of the team's tasks existed by end of that day (created_count), how many were done
    by then (completed_count), and the difference (open_count). Reconstructed from
    created_at/completed_at rather than a new snapshot table -- no history is lost even for a
    day nobody queried at the time, at the cost of one query per request. The two timestamp lists are
    sorted once and each day is a binary search, so the work is tasks x log(tasks) + days x log(tasks),
    not tasks x days.
    """
    # Only the two timestamps are selected, not whole Task objects.
    tasks = (
        db.session.query(Task.created_at, Task.completed_at)
        .join(Project, Task.project_id == Project.id)
        .filter(Project.team_id == team_id)
        .all()
    )

    created_sorted = sorted(created for created, _ in tasks)
    completed_sorted = sorted(completed for _, completed in tasks if completed)

    today = utcnow().date()
    start = today - timedelta(days=days - 1)
    series = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        # A day's cutoff is the instant just before the next day starts (UTC), so a task
        # created or completed any time during that day is counted "by end of day".
        cutoff = utcnow().replace(
            year=day.year, month=day.month, day=day.day, hour=23, minute=59, second=59, microsecond=999999
        )
        created_count = bisect_right(created_sorted, cutoff)
        completed_count = bisect_right(completed_sorted, cutoff)
        series.append(
            {
                "date": day.isoformat(),
                "created_count": created_count,
                "completed_count": completed_count,
                "open_count": created_count - completed_count,
            }
        )

    return {"team_id": team_id, "days": days, "series": series}


def _is_current_burndown(snapshot):
    """A cached burndown that ends today. One of another shape (written by an older build) is a miss, not a 500."""
    try:
        return snapshot["series"][-1]["date"] == utcnow().date().isoformat()
    except (KeyError, IndexError, TypeError):
        return False


def burndown_for_team(team_id, days=BURNDOWN_DEFAULT_DAYS):
    """The cached burndown snapshot for team_id at the default window, or a live computation
    for any other window or on a cache miss."""
    if days == BURNDOWN_DEFAULT_DAYS:
        cached = CacheService.get(f"{BURNDOWN_CACHE_KEY_PREFIX}{team_id}")
        # A snapshot cached before UTC midnight still ends yesterday; only one ending today is current.
        if _is_current_burndown(cached):
            return cached
    return _compute_burndown(team_id, days)


def refresh_all_teams():
    """Recompute and cache every team's workload, cycle-time and burndown snapshots. Called by
    beat; returns the number of teams refreshed."""
    team_ids = [row[0] for row in db.session.query(Team.id).all()]
    for team_id in team_ids:
        CacheService.set(f"{CACHE_KEY_PREFIX}{team_id}", _compute_workload(team_id), expiration=CACHE_TTL_SECONDS)
        CacheService.set(
            f"{CYCLE_TIME_CACHE_KEY_PREFIX}{team_id}", _compute_cycle_time(team_id), expiration=CACHE_TTL_SECONDS
        )
        CacheService.set(
            f"{BURNDOWN_CACHE_KEY_PREFIX}{team_id}", _compute_burndown(team_id), expiration=CACHE_TTL_SECONDS
        )
    return len(team_ids)
