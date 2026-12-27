from flask import jsonify, request

from ...models.preload import projects_to_dicts, tasks_to_dicts
from ...services.search import search_tasks_and_projects
from ...utils.decorators import get_current_user_or_401, jwt_or_api_key_required
from ...utils.validation import has_control_characters
from . import api_v1

MIN_QUERY_LENGTH = 2
MAX_QUERY_LENGTH = 200


@api_v1.route("/search", methods=["GET"])
@jwt_or_api_key_required
def search():
    """
    Search tasks (title, description) and projects (name), scoped to the caller's team.
    Accepts an X-Api-Key of "read" scope (G6) instead of a JWT.
    ---
    tags:
      - Search
    security:
      - Bearer: []
      - ApiKeyAuth: []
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
      403:
        description: The account is disabled
    """
    user, error_response = get_current_user_or_401(allow_api_key_scope="read")
    if error_response:
        return error_response

    q = (request.args.get("q") or "").strip()
    # A control character (a NUL above all) is refused by the PostgreSQL driver as a 500.
    if has_control_characters(q):
        return jsonify({"error": "q must not contain control characters"}), 400
    if len(q) < MIN_QUERY_LENGTH:
        return jsonify({"error": f"q must be at least {MIN_QUERY_LENGTH} characters"}), 400
    if len(q) > MAX_QUERY_LENGTH:
        return jsonify({"error": f"q must be at most {MAX_QUERY_LENGTH} characters"}), 400

    tasks, projects = search_tasks_and_projects(q, user)

    return jsonify({"tasks": tasks_to_dicts(tasks), "projects": projects_to_dicts(projects)}), 200
