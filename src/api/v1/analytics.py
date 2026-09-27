from flask import jsonify, request
from flask_jwt_extended import jwt_required

from ...services.analytics import workload_for_team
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
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    team_id, error_response = _resolve_team_id()
    if error_response:
        return error_response

    if user.role == "admin":
        if team_id is None:
            if user.team_id is None:
                return jsonify({"error": "team_id is required"}), 400
            team_id = user.team_id
    else:
        if user.team_id is None:
            return jsonify({"error": "you have no team"}), 400
        if team_id is not None and team_id != user.team_id:
            return jsonify({"error": "Access denied"}), 403
        team_id = user.team_id

    return jsonify(workload_for_team(team_id)), 200
