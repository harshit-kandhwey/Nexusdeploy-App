"""
G5: workload analytics — task counts by status, per team and per assignee within it.

Cached in Redis and refreshed on a schedule by beat (tasks.refresh_workload_analytics), so a
request is a cache read, not a live aggregate query, under normal load. A cache miss (nothing
cached yet, or a Redis outage — CacheService.get() already fails open and returns None) falls
back to computing it live in the request: slower, but correct, never a 500.

Burndown and cycle-time (the other two metrics G5 names) are not implemented yet — each needs
its own aggregation and is left as follow-up rather than folded into one commit.
"""

from collections import defaultdict

from ..extensions import db
from ..models.project import Project
from ..models.task import Task
from ..models.team import Team
from ..services.cache_service import CacheService

CACHE_KEY_PREFIX = "analytics:workload:team:"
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


def refresh_all_teams():
    """Recompute and cache every team's workload snapshot. Called by beat; returns the count."""
    team_ids = [row[0] for row in db.session.query(Team.id).all()]
    for team_id in team_ids:
        CacheService.set(f"{CACHE_KEY_PREFIX}{team_id}", _compute_workload(team_id), expiration=CACHE_TTL_SECONDS)
    return len(team_ids)
