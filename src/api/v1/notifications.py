from flask import jsonify, request
from flask_jwt_extended import jwt_required

from ...extensions import db
from ...models.notification import Notification
from ...models.types import utcnow
from ...utils.decorators import get_current_user_or_401
from ...utils.pagination import parse_pagination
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
    responses:
      200:
        description: List of notifications
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    query = Notification.query.filter_by(user_id=user.id)
    if request.args.get("unread", "").lower() in ("1", "true"):
        query = query.filter(Notification.read_at.is_(None))

    page, per_page = parse_pagination(request.args)
    notifications = query.order_by(Notification.created_at.desc(), Notification.id.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    return (
        jsonify(
            {
                "notifications": [n.to_dict() for n in notifications.items],
                "total": notifications.total,
                "page": page,
                "per_page": per_page,
            }
        ),
        200,
    )


@api_v1.route("/notifications/<int:notification_id>/read", methods=["PUT"])
@jwt_required()
def mark_notification_read(notification_id):
    """Mark one of the caller's own notifications as read"""
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    notification = db.get_or_404(Notification, notification_id)
    if notification.user_id != user.id:
        return jsonify({"error": "Access denied"}), 403

    if notification.read_at is None:
        notification.read_at = utcnow()
        db.session.commit()

    return jsonify(notification.to_dict()), 200
