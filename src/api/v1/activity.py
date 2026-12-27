from flask import jsonify, request
from flask_jwt_extended import jwt_required

from ...extensions import db
from ...models.attachment import Attachment
from ...models.audit_log import AuditLog
from ...models.comment import Comment
from ...models.preload import audit_logs_to_dicts
from ...models.project import Project
from ...models.task import Task
from ...utils.decorators import get_current_user_or_401, not_found
from ...utils.pagination import parse_pagination
from . import api_v1


@api_v1.route("/projects/<int:project_id>/activity", methods=["GET"])
@jwt_required()
def project_activity(project_id):
    """
    G4: a project's activity feed — audit_logs entries for the project itself, its tasks, and
    those tasks' comments and attachments, newest first, paginated the same way as every other
    list endpoint.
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
      400:
        description: Invalid page or cursor
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    project = db.get_or_404(Project, project_id)
    if user.role != "admin" and (not user.team or project.team_id != user.team.id):
        return not_found()

    # Ids are selected as subqueries, so the database filters the audit log in one statement
    # instead of loading every task, comment and attachment of the project into Python first.
    task_ids = db.select(Task.id).where(Task.project_id == project.id)
    comment_ids = db.select(Comment.id).join(Task, Comment.task_id == Task.id).where(Task.project_id == project.id)
    attachment_ids = (
        db.select(Attachment.id).join(Task, Attachment.task_id == Task.id).where(Task.project_id == project.id)
    )
    query = AuditLog.query.filter(
        db.or_(
            db.and_(AuditLog.entity_type == "project", AuditLog.entity_id == project.id),
            db.and_(AuditLog.entity_type == "task", AuditLog.entity_id.in_(task_ids)),
            db.and_(AuditLog.entity_type == "comment", AuditLog.entity_id.in_(comment_ids)),
            db.and_(AuditLog.entity_type == "attachment", AuditLog.entity_id.in_(attachment_ids)),
        )
    )

    page, per_page = parse_pagination(request.args)
    activity = query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    return (
        jsonify(
            {
                "activity": audit_logs_to_dicts(activity.items),
                "total": activity.total,
                "pages": activity.pages,
                "current_page": activity.page,
            }
        ),
        200,
    )
