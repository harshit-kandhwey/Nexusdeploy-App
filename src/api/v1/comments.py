from flask import current_app, jsonify, request
from flask_jwt_extended import jwt_required

from ...extensions import db
from ...models.audit_log import AuditLog
from ...models.comment import Comment
from ...models.preload import comments_to_dicts
from ...models.task import Task
from ...schemas import load_body
from ...schemas.comments import CommentCreate
from ...services.mentions import resolve_mentioned_users
from ...utils.decorators import get_current_user_or_401, jwt_or_api_key_required, not_found
from . import api_v1


@api_v1.route("/tasks/<int:task_id>/comments", methods=["GET"])
@jwt_required()
def get_comments(task_id):
    """
    Get all comments for a task
    ---
    tags:
      - Comments
    security:
      - Bearer: []
    parameters:
      - name: task_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: The task's comments
      404:
        description: No such record, or it belongs to another team
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    task = db.get_or_404(Task, task_id)

    if user.role != "admin" and (not user.team or task.project.team_id != user.team.id):
        return not_found()

    return (
        jsonify(
            {
                "comments": comments_to_dicts(task.comments),
                "count": len(task.comments),
            }
        ),
        200,
    )


@api_v1.route("/tasks/<int:task_id>/comments", methods=["POST"])
@jwt_or_api_key_required
def create_comment(task_id):
    """
    Add a comment to a task
    ---
    tags:
      - Comments
    security:
      - Bearer: []
      - ApiKeyAuth: []
    parameters:
      - name: task_id
        in: path
        type: integer
        required: true
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - content
          properties:
            content:
              type: string
    responses:
      201:
        description: Comment created
      400:
        description: Validation error
      403:
        description: A read-scope API key, or the account is disabled
    """
    user, error_response = get_current_user_or_401(allow_api_key_scope="write")
    if error_response:
        return error_response

    user_id = user.id
    task = db.get_or_404(Task, task_id)

    if user.role != "admin" and (not user.team or task.project.team_id != user.team.id):
        return not_found()

    data = load_body(CommentCreate)

    comment = Comment(content=data["content"], task_id=task_id, author_id=user_id)

    db.session.add(comment)
    db.session.flush()  # assigns comment.id without committing

    audit = AuditLog(
        user_id=user_id,
        action="created",
        entity_type="comment",
        entity_id=comment.id,
        changes={"task_id": task_id},
        ip_address=request.remote_addr,
    )
    db.session.add(audit)
    db.session.commit()

    # Notify the assignee and every watcher (G4), except whoever just wrote the comment.
    # A set: the assignee may also be a watcher, and each recipient is notified once.
    recipient_ids = {watcher.id for watcher in task.watchers}
    if task.assignee_id:
        recipient_ids.add(task.assignee_id)
    recipient_ids.discard(user_id)

    # A mentioned recipient (G4) gets the more specific "mention" notification instead of
    # the plain comment one, even if they are also the assignee or a watcher -- one
    # notification per comment per person, not two.
    mentioned_users = resolve_mentioned_users(data["content"], task.project.team_id, exclude_user_id=user_id)
    mentioned_ids = {u.id for u in mentioned_users}
    recipient_ids -= mentioned_ids

    if recipient_ids:
        from ...tasks.email_tasks import send_comment_notification

        # After the commit above; a broker failure must not fail a saved comment.
        for recipient_id in recipient_ids:
            try:
                send_comment_notification.delay(comment.id, recipient_id)
            except Exception:
                current_app.logger.exception(
                    "Could not queue the comment notification for comment %s, user %s", comment.id, recipient_id
                )

    if mentioned_ids:
        from ...tasks.email_tasks import send_mention_notification

        for recipient_id in mentioned_ids:
            try:
                send_mention_notification.delay(comment.id, recipient_id)
            except Exception:
                current_app.logger.exception(
                    "Could not queue the mention notification for comment %s, user %s", comment.id, recipient_id
                )

    return jsonify(comment.to_dict()), 201
