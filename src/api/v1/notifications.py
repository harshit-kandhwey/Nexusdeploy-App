from flask import jsonify, request
from flask_jwt_extended import jwt_required

from ...extensions import db
from ...models.notification import Notification
from ...models.types import utcnow
from ...utils.decorators import get_current_user_or_401, not_found
from ...utils.pagination import cursor_paginate, encode_cursor, parse_pagination
from . import api_v1


@api_v1.route("/notifications", methods=["GET"])
@jwt_required()
def get_notifications():
    """
    Get the caller's own notifications, most recent first
    ---
    tags:
      - Notifications
    security:
      - Bearer: []
    parameters:
      - name: unread
        in: query
        type: boolean
        required: false
      - name: cursor
        in: query
        type: string
        description: Opt-in keyset pagination (G7), same contract as GET /tasks.
    responses:
      200:
        description: List of notifications
      400:
        description: cursor is not a valid token
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    query = Notification.query.filter_by(user_id=user.id)
    if request.args.get("unread", "").lower() in ("1", "true"):
        query = query.filter(Notification.read_at.is_(None))

    page, per_page = parse_pagination(request.args)

    cursor_param = request.args.get("cursor")
    if cursor_param:
        items, next_cursor, error_message = cursor_paginate(query, Notification, cursor_param, per_page)
        if error_message:
            return jsonify({"error": error_message}), 400
        return jsonify({"notifications": [n.to_dict() for n in items], "next_cursor": next_cursor}), 200

    notifications = query.order_by(Notification.created_at.desc(), Notification.id.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    next_cursor = None
    if notifications.items and notifications.has_next:
        last = notifications.items[-1]
        next_cursor = encode_cursor(last.created_at, last.id)

    return (
        jsonify(
            {
                "notifications": [n.to_dict() for n in notifications.items],
                "total": notifications.total,
                "page": page,
                "per_page": per_page,
                "next_cursor": next_cursor,
            }
        ),
        200,
    )


@api_v1.route("/notifications/<int:notification_id>/read", methods=["PUT"])
@jwt_required()
def mark_notification_read(notification_id):
    """
    Mark one of the caller's own notifications as read
    ---
    tags:
      - Notifications
    security:
      - Bearer: []
    parameters:
      - name: notification_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: The notification
      404:
        description: No such notification of yours
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    notification = db.get_or_404(Notification, notification_id)
    if notification.user_id != user.id:
        return not_found()

    if notification.read_at is None:
        notification.read_at = utcnow()
        db.session.commit()

    return jsonify(notification.to_dict()), 200
