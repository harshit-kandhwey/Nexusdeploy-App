from flask import current_app, jsonify, request
from flask_jwt_extended import jwt_required

from ...extensions import db, limiter
from ...models.team import Team
from ...services.analytics import (
    BURNDOWN_DEFAULT_DAYS,
    BURNDOWN_MAX_DAYS,
    burndown_for_team,
    cycle_time_for_team,
    workload_for_team,
)
from ...utils.decorators import get_current_user_or_401, role_required
from . import api_v1


def _resolve_team_id():
    """Parse team_id the same way GET /tasks parses project_id: absent is None, present-but-not-
    an-integer is a 400, distinguishable from "not provided"."""
    raw = request.args.get("team_id")
    if not raw:
        return None, None
    team_id = request.args.get("team_id", type=int)
    if team_id is None:
        return None, (jsonify({"error": "team_id must be an integer"}), 400)
    return team_id, None


def _team_for_caller(user):
    """
    The team_id an analytics request should run against: a manager is pinned to their own team
    (team_id, if given, must match it); an admin may pass team_id for any team, defaulting to
    their own if they have one. Returns (team_id, error_response) where one is None.
    """
    team_id, error_response = _resolve_team_id()
    if error_response:
        return None, error_response

    if user.role == "admin":
        if team_id is None:
            if user.team_id is None:
                return None, (jsonify({"error": "team_id is required"}), 400)
            team_id = user.team_id
        # A team that does not exist is a 404, not an empty snapshot that gets cached under its id.
        if db.session.get(Team, team_id) is None:
            return None, (jsonify({"error": "Team not found"}), 404)
    else:
        if user.team_id is None:
            return None, (jsonify({"error": "you have no team"}), 400)
        if team_id is not None and team_id != user.team_id:
            return None, (jsonify({"error": "Access denied"}), 403)
        team_id = user.team_id

    return team_id, None


@api_v1.route("/analytics/workload", methods=["GET"])
@jwt_required()
@role_required(["admin", "manager"])
def workload_analytics():
    """
    Task counts by status, overall and per assignee, for a team (G5). A manager sees only
    their own team; an admin may pass team_id to see any team (defaulting to their own, if
    they have one). Served from a cache beat refreshes periodically; computed live on a miss.
    ---
    tags:
      - Analytics
    security:
      - Bearer: []
    parameters:
      - name: team_id
        in: query
        type: integer
        required: false
    responses:
      200:
        description: Workload snapshot (total_tasks, by_status, by_assignee)
      400:
        description: team_id not an integer, or no team_id and the caller has no team of their own
      403:
        description: A manager asked for a team that is not their own
      404:
        description: No such team
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    team_id, error_response = _team_for_caller(user)
    if error_response:
        return error_response

    return jsonify(workload_for_team(team_id)), 200


@api_v1.route("/analytics/cycle-time", methods=["GET"])
@jwt_required()
@role_required(["admin", "manager"])
def cycle_time_analytics():
    """
    Time from creation to completion for a team's done tasks (G5): count, average and median
    hours. A manager sees only their own team; an admin may pass team_id to see any team
    (defaulting to their own, if they have one). Served from a cache beat refreshes
    periodically; computed live on a miss.
    ---
    tags:
      - Analytics
    security:
      - Bearer: []
    parameters:
      - name: team_id
        in: query
        type: integer
        required: false
    responses:
      200:
        description: Cycle-time snapshot (completed_tasks, average_hours, median_hours)
      400:
        description: team_id not an integer, or no team_id and the caller has no team of their own
      403:
        description: A manager asked for a team that is not their own
      404:
        description: No such team
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    team_id, error_response = _team_for_caller(user)
    if error_response:
        return error_response

    return jsonify(cycle_time_for_team(team_id)), 200


def _burndown_is_cached_or_refused():
    """
    True for a request the live-burndown limit does not apply to: the cached default window, and a `days` that
    is not an integer or is out of range (answered 400 without touching the database).
    """
    if "days" not in request.args:
        return True
    days = request.args.get("days", type=int)
    return days is None or days == BURNDOWN_DEFAULT_DAYS or not (1 <= days <= BURNDOWN_MAX_DAYS)


@api_v1.route("/analytics/burndown", methods=["GET"])
@jwt_required()
@role_required(["admin", "manager"])
@limiter.limit(lambda: current_app.config["BURNDOWN_LIVE_RATE_LIMIT"], exempt_when=_burndown_is_cached_or_refused)
def burndown_analytics():
    """
    A daily series of created/completed/open task counts for a team's last N days (G5,
    default 14, max 30). A manager sees only their own team; an admin may pass team_id to see
    any team (defaulting to their own, if they have one). Only the default window is cached
    and beat-refreshed; any other `days` value is computed live on every request and is rate
    limited (BURNDOWN_LIVE_RATE_LIMIT, default 20 per hour per user).
    ---
    tags:
      - Analytics
    security:
      - Bearer: []
    parameters:
      - name: team_id
        in: query
        type: integer
        required: false
      - name: days
        in: query
        type: integer
        required: false
        description: 1 to 30, default 14.
    responses:
      200:
        description: Burndown series (date, created_count, completed_count, open_count per day)
      400:
        description: team_id or days is invalid, or no team_id and the caller has no team of their own
      403:
        description: A manager asked for a team that is not their own
      429:
        description: Too many live (non-default) windows requested
      404:
        description: No such team
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    team_id, error_response = _team_for_caller(user)
    if error_response:
        return error_response

    days = BURNDOWN_DEFAULT_DAYS
    if "days" in request.args:
        days = request.args.get("days", type=int)
        if days is None:
            return jsonify({"error": "days must be an integer"}), 400
        if not (1 <= days <= BURNDOWN_MAX_DAYS):
            return jsonify({"error": f"days must be between 1 and {BURNDOWN_MAX_DAYS}"}), 400

    return jsonify(burndown_for_team(team_id, days)), 200
