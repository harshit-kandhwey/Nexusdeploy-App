from flask import jsonify, request
from flask_jwt_extended import jwt_required
from sqlalchemy.exc import InvalidRequestError

from ...extensions import db
from ...models.audit_log import AuditLog
from ...models.preload import projects_to_dicts
from ...models.project import Project
from ...models.team import Team
from ...schemas import load_body
from ...schemas.projects import ProjectCreate, ProjectUpdate
from ...services import idempotency
from ...utils.decorators import get_current_user_or_401, not_found, role_required
from ...utils.etag import body_fingerprint, compute_etag, if_match_mismatch
from ...utils.pagination import cursor_paginate, encode_cursor, parse_pagination
from ...utils.validation import read_json, resolve_entity
from . import api_v1


def _get_real_ip():
    """Return the client IP address.

    Behind a reverse proxy, set TRUSTED_PROXY_COUNT to the number of trusted
    hops: create_app then wraps the app in ProxyFix, and request.remote_addr is
    already the real client. Never read X-Forwarded-For here; any client can
    set that header.
    """
    return request.remote_addr


def _project_response(project):
    # The ETag covers the whole body: task_count and team_name change without moving the project's updated_at.
    body = project.to_dict()
    response = jsonify(body)
    response.headers["ETag"] = compute_etag(project, body_fingerprint(body))
    return response


@api_v1.route("/projects", methods=["GET"])
@jwt_required()
def get_projects():
    """
    Get all projects
    ---
    tags:
      - Projects
    security:
      - Bearer: []
    parameters:
      - name: cursor
        in: query
        type: string
        description: Opt-in keyset pagination (G7), same contract as GET /tasks.
    responses:
      200:
        description: List of projects
      400:
        description: cursor is not a valid token
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    page, per_page = parse_pagination(request.args)

    if user.role == "admin":
        query = Project.query
    elif user.team:
        query = Project.query.filter_by(team_id=user.team.id)
    else:
        return jsonify({"projects": [], "total": 0, "pages": 0, "current_page": 1, "next_cursor": None}), 200

    cursor_param = request.args.get("cursor")
    if cursor_param:
        items, next_cursor, error_message = cursor_paginate(query, Project, cursor_param, per_page)
        if error_message:
            return jsonify({"error": error_message}), 400
        return jsonify({"projects": projects_to_dicts(items), "next_cursor": next_cursor}), 200

    projects = query.order_by(Project.created_at.desc(), Project.id.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    next_cursor = None
    if projects.items and projects.has_next:
        last = projects.items[-1]
        next_cursor = encode_cursor(last.created_at, last.id)

    return (
        jsonify(
            {
                "projects": projects_to_dicts(projects.items),
                "total": projects.total,
                "pages": projects.pages,
                "current_page": projects.page,
                "next_cursor": next_cursor,
            }
        ),
        200,
    )


@api_v1.route("/projects/<int:project_id>", methods=["GET"])
@jwt_required()
def get_project(project_id):
    """
    Get project by ID
    ---
    tags:
      - Projects
    security:
      - Bearer: []
    parameters:
      - name: project_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: The project, with its ETag (it changes when any returned field does, task_count included)
      404:
        description: No such record, or it belongs to another team
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    project = db.get_or_404(Project, project_id)

    # Enforce team-based access — admins see all, others only their team's projects
    if user.role != "admin" and (not user.team or project.team_id != user.team.id):
        return not_found()

    return _project_response(project), 200


@api_v1.route("/projects", methods=["POST"])
@jwt_required()
@role_required(["admin", "manager"])
def create_project():
    """
    Create a new project (manager/admin only)
    ---
    tags:
      - Projects
    security:
      - Bearer: []
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - name
            - team_id
          properties:
            name:
              type: string
            description:
              type: string
            team_id:
              type: integer
      - name: Idempotency-Key
        in: header
        type: string
        required: false
        description: A retry with the same key and body replays the first response instead of creating a second project.
    responses:
      201:
        description: Project created
      409:
        description: The Idempotency-Key was reused with a different body, or a request with it is still running
      400:
        description: Validation error
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    user_id = user.id

    idempotency_key = request.headers.get("Idempotency-Key")
    raw_body = read_json(request) or {}
    if idempotency_key:
        cached_status, cached_body = idempotency.begin(user_id, "POST /projects", idempotency_key, raw_body)
        if cached_status is not None:
            return jsonify(cached_body), cached_status

    # The key stays reserved while this request runs. One that ends without a created resource (a 4xx, an
    # error) gives it back, so the client can correct the request and retry with the same key.
    try:
        result = _create_project(user, user_id)
    except BaseException:
        if idempotency_key:
            idempotency.release(user_id, "POST /projects", idempotency_key)
        raise
    response, status = result if isinstance(result, tuple) else (result, result.status_code)
    if idempotency_key:
        if status == 201:
            idempotency.finish(user_id, "POST /projects", idempotency_key, raw_body, 201, response.get_json())
        else:
            idempotency.release(user_id, "POST /projects", idempotency_key)
    return result


def _create_project(user, user_id):
    data = load_body(ProjectCreate)
    # role_required gate-kept admin/manager, but a manager may only create
    # projects for their own team — otherwise a manager of one team can seed
    # projects into another team. Decided on the id alone, before the team is looked up, so a
    # team that does not exist answers the same 403 as one that does (no probing of team ids).
    if user.role != "admin" and (not user.team or data["team_id"] != user.team.id):
        return jsonify({"error": "Access denied"}), 403

    # An unknown team_id would otherwise reach the DB as a foreign-key
    # violation, an IntegrityError and a 500 rather than a 400.
    team = resolve_entity(db.session, Team, data["team_id"], "team_id")

    project = Project(
        name=data["name"],
        description=data["description"],
        team_id=team.id,
    )

    db.session.add(project)
    db.session.flush()  # assigns project.id without committing

    audit = AuditLog(
        user_id=user_id,
        action="created",
        entity_type="project",
        entity_id=project.id,
        changes={"name": project.name, "team_id": project.team_id},
        ip_address=_get_real_ip(),
    )
    db.session.add(audit)
    db.session.commit()

    response_body = project.to_dict()
    return jsonify(response_body), 201


@api_v1.route("/projects/<int:project_id>", methods=["PUT"])
@jwt_required()
@role_required(["admin", "manager"])
def update_project(project_id):
    """
    Update a project (manager/admin only)
    ---
    tags:
      - Projects
    security:
      - Bearer: []
    parameters:
      - name: project_id
        in: path
        type: integer
        required: true
      - name: If-Match
        in: header
        type: string
        required: false
        description: >
          The project's current ETag (from GET). A mismatch means something GET returns has changed since you read
          it: the project itself, or a value taken from another record (task_count, team_name).
      - name: body
        in: body
        schema:
          type: object
          properties:
            name:
              type: string
            description:
              type: string
            status:
              type: string
    responses:
      200:
        description: Project updated
      412:
        description: If-Match did not match the project's current ETag (also when only task_count or team_name changed)
      400:
        description: Validation error
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    # Read without a lock first and answer an outsider before locking anything: a caller outside the
    # team must not hold the row for the length of their request while a team member's PUT waits.
    project = db.get_or_404(Project, project_id)

    # Admins can update any project; managers only their team's projects
    if user.role != "admin" and (not user.team or project.team_id != user.team.id):
        return not_found()

    # Row lock taken before the If-Match check, re-reading the row so the check sees the committed
    # state: a concurrent PUT cannot pass the same check and then overwrite this one's write (lost
    # update). Released at commit.
    try:
        db.session.refresh(project, with_for_update=True)
    except InvalidRequestError:  # deleted since the read above
        return not_found()

    if if_match_mismatch(request, project, body_fingerprint(project.to_dict())):
        return jsonify({"error": "If-Match did not match the current version of this project"}), 412

    data = load_body(ProjectUpdate, partial=True)

    changes = {}
    if "name" in data:
        changes["name"] = {"old": project.name, "new": data["name"]}
        project.name = data["name"]
    if "description" in data:
        changes["description"] = {"old": project.description, "new": data["description"]}
        project.description = data["description"]
    if "status" in data:
        changes["status"] = {"old": project.status, "new": data["status"]}
        project.status = data["status"]

    db.session.flush()  # persist changes without committing

    # Only write audit log when something actually changed
    if changes:
        audit = AuditLog(
            user_id=user.id,
            action="updated",
            entity_type="project",
            entity_id=project.id,
            changes=changes,
            ip_address=_get_real_ip(),
        )
        db.session.add(audit)

    db.session.commit()
    return _project_response(project), 200
