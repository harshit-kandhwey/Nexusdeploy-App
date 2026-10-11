from flask import jsonify
from flask_jwt_extended import jwt_required
from sqlalchemy.exc import IntegrityError

from ...extensions import db
from ...models.task import Task
from ...utils.decorators import get_current_user_or_401, not_found
from . import api_v1


def _task_or_denied(task_id, user):
    """The task, or an error response if it doesn't exist or the caller can't see it —
    the same visibility rule every other task sub-resource route uses."""
    task = db.get_or_404(Task, task_id)
    if user.role != "admin" and (not user.team or task.project.team_id != user.team.id):
        return None, not_found()
    return task, None


@api_v1.route("/tasks/<int:task_id>/watchers", methods=["GET"])
@jwt_required()
def get_watchers(task_id):
    """
    List a task's watchers (G4) — who gets notified of its comments beyond the assignee.
    ---
    tags:
      - Watchers
    security:
      - Bearer: []
    parameters:
      - name: task_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: The task's watchers
      403:
        description: Access denied (not your team)
      404:
        description: Task not found
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    task, error_response = _task_or_denied(task_id, user)
    if error_response:
        return error_response

    return jsonify({"watchers": [w.to_public_dict() for w in task.watchers]}), 200


@api_v1.route("/tasks/<int:task_id>/watch", methods=["POST"])
@jwt_required()
def watch_task(task_id):
    """
    Watch a task (G4): the caller starts getting notified of its comments, the same way its
    assignee already does. Idempotent — watching a task you already watch is still 200.
    ---
    tags:
      - Watchers
    security:
      - Bearer: []
    parameters:
      - name: task_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: Now watching (or already was)
      403:
        description: Access denied (not your team)
      404:
        description: Task not found
      409:
        description: The watch could not be recorded; try again
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    task, error_response = _task_or_denied(task_id, user)
    if error_response:
        return error_response

    if user not in task.watchers:
        task.watchers.append(user)
        try:
            db.session.commit()
        except IntegrityError:
            # Usually a concurrent request from this user inserted the same watch first. The rollback discarded
            # this request's own insert and expired everything loaded, so the answer is read from the database
            # again: success only if the watch row exists, whatever else made the insert fail.
            db.session.rollback()
            task = db.session.get(Task, task_id)
            if task is None:
                return not_found()  # deleted while this request ran
            if user not in task.watchers:
                return jsonify({"error": "The watch could not be recorded; try again"}), 409

    return jsonify({"watching": True, "watcher_count": len(task.watchers)}), 200


@api_v1.route("/tasks/<int:task_id>/watch", methods=["DELETE"])
@jwt_required()
def unwatch_task(task_id):
    """
    Stop watching a task (G4). Idempotent — unwatching a task you don't watch is still 200.
    ---
    tags:
      - Watchers
    security:
      - Bearer: []
    parameters:
      - name: task_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: No longer watching (or never was)
      403:
        description: Access denied (not your team)
      404:
        description: Task not found
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    task, error_response = _task_or_denied(task_id, user)
    if error_response:
        return error_response

    if user in task.watchers:
        task.watchers.remove(user)
        db.session.commit()

    return jsonify({"watching": False, "watcher_count": len(task.watchers)}), 200
