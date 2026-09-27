from flask import jsonify, request
from flask_jwt_extended import jwt_required

from ...extensions import db
from ...models.audit_log import AuditLog
from ...models.project import Project
from ...utils.decorators import get_current_user_or_401
from ...utils.pagination import parse_pagination
from . import api_v1


@api_v1.route("/projects/<int:project_id>/activity", methods=["GET"])
@jwt_required()
def project_activity(project_id):
    """
    G4: a project's activity feed — audit_logs entries for the project itself and its tasks,
    newest first, paginated the same way as every other list endpoint. Comments and
    attachments are not included yet: each writes audit_logs under its own entity_type, left
    as follow-up rather than folded into this commit.
    ---
    tags:
      - Activity
    security:
      - Bearer: []
    parameters:
      - name: project_id
        in: path
        type: integer
        required: true
      - name: page
        in: query
        type: integer
      - name: per_page
        in: query
        type: integer
    responses:
      200:
        description: Paginated activity feed
      403:
        description: Access denied (not your team)
      404:
        description: Project not found
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    project = db.get_or_404(Project, project_id)
    if user.role != "admin" and (not user.team or project.team_id != user.team.id):
        return jsonify({"error": "Access denied"}), 403

    task_ids = [task.id for task in project.tasks]
    query = AuditLog.query.filter(
        db.or_(
            db.and_(AuditLog.entity_type == "project", AuditLog.entity_id == project.id),
            db.and_(AuditLog.entity_type == "task", AuditLog.entity_id.in_(task_ids)),
        )
    )

    page, per_page = parse_pagination(request.args)
    activity = query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    return (
        jsonify(
            {
                "activity": [row.to_dict() for row in activity.items],
                "total": activity.total,
                "pages": activity.pages,
                "current_page": activity.page,
            }
        ),
        200,
    )
