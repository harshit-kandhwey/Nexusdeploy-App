from flask import jsonify, request
from flask_jwt_extended import jwt_required

from ...services.search import search_tasks_and_projects
from ...utils.decorators import get_current_user_or_401
from . import api_v1

MIN_QUERY_LENGTH = 2
MAX_QUERY_LENGTH = 200


@api_v1.route("/search", methods=["GET"])
@jwt_required()
def search():
    """
    Search tasks (title, description) and projects (name), scoped to the caller's team.
    ---
    tags:
      - Search
    security:
      - Bearer: []
    parameters:
      - name: q
        in: query
        type: string
        required: true
    responses:
      200:
        description: Matching tasks and projects
      400:
        description: q missing, too short or too long
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    q = (request.args.get("q") or "").strip()
    if len(q) < MIN_QUERY_LENGTH:
        return jsonify({"error": f"q must be at least {MIN_QUERY_LENGTH} characters"}), 400
    if len(q) > MAX_QUERY_LENGTH:
        return jsonify({"error": f"q must be at most {MAX_QUERY_LENGTH} characters"}), 400

    tasks, projects = search_tasks_and_projects(q, user)

    return jsonify({"tasks": [t.to_dict() for t in tasks], "projects": [p.to_dict() for p in projects]}), 200
