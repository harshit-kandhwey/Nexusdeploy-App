from flask import jsonify, request
from flask_jwt_extended import jwt_required

from ...extensions import db
from ...models.audit_log import AuditLog
from ...models.project import Project
from ...models.team import Team
from ...utils.decorators import get_current_user_or_401, role_required
from ...utils.validation import (
    DESCRIPTION_MAX,
    PROJECT_NAME_MAX,
    PROJECT_STATUSES,
    ValidationError,
    get_json_body,
    require_fields,
    resolve_entity,
    validate_choice,
    validate_text,
)
from . import api_v1


def _get_real_ip():
    """Return the client IP address.

    Behind a reverse proxy, set TRUSTED_PROXY_COUNT to the number of trusted
    hops: create_app then wraps the app in ProxyFix, and request.remote_addr is
    already the real client. Never read X-Forwarded-For here; any client can
    set that header.
    """
    return request.remote_addr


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
    responses:
      200:
        description: List of projects
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    page = max(request.args.get("page", 1, type=int), 1)
    per_page = max(1, min(request.args.get("per_page", 20, type=int), 100))

    if user.role == "admin":
        query = Project.query
    elif user.team:
        query = Project.query.filter_by(team_id=user.team.id)
    else:
        return jsonify({"projects": [], "total": 0, "pages": 0, "current_page": 1}), 200

    projects = query.order_by(Project.created_at.desc()).paginate(page=page, per_page=per_page, error_out=False)
    return (
        jsonify(
            {
                "projects": [p.to_dict() for p in projects.items],
                "total": projects.total,
                "pages": projects.pages,
                "current_page": projects.page,
            }
        ),
        200,
    )


@api_v1.route("/projects/<int:project_id>", methods=["GET"])
@jwt_required()
def get_project(project_id):
    """Get project by ID"""
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    project = db.get_or_404(Project, project_id)

    # Enforce team-based access — admins see all, others only their team's projects
    if user.role != "admin" and (not user.team or project.team_id != user.team.id):
        return jsonify({"error": "Access denied"}), 403

    return jsonify(project.to_dict()), 200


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
    responses:
      201:
        description: Project created
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    user_id = user.id

    try:
        data = get_json_body(request, required=True)
        require_fields(data, "name", "team_id")

        # An unknown team_id would otherwise reach the DB as a foreign-key
        # violation — an IntegrityError and a 500 rather than a 400.
        team = resolve_entity(db.session, Team, data["team_id"], "team_id")
        name = validate_text(data["name"], "name", PROJECT_NAME_MAX)
        description = validate_text(
            data.get("description", ""), "description", DESCRIPTION_MAX, required=False, allow_null=True, strip=False
        )
    except ValidationError as e:
        return jsonify({"error": e.message}), 400

    # role_required gate-kept admin/manager, but a manager may only create
    # projects for their own team — otherwise a manager of one team can seed
    # projects into another team.
    if user.role != "admin" and (not user.team or team.id != user.team.id):
        return jsonify({"error": "Access denied"}), 403

    project = Project(
        name=name,
        description=description,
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

    return jsonify(project.to_dict()), 201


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
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    project = db.get_or_404(Project, project_id)

    # Admins can update any project; managers only their team's projects
    if user.role != "admin" and (not user.team or project.team_id != user.team.id):
        return jsonify({"error": "Access denied"}), 403

    try:
        data = get_json_body(request, required=True)
        if "name" in data:
            data["name"] = validate_text(data["name"], "name", PROJECT_NAME_MAX)
        if "description" in data:
            data["description"] = validate_text(
                data["description"], "description", DESCRIPTION_MAX, required=False, allow_null=True, strip=False
            )
        if "status" in data:
            validate_choice(data["status"], PROJECT_STATUSES, "status")
    except ValidationError as e:
        return jsonify({"error": e.message}), 400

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
    return jsonify(project.to_dict()), 200
