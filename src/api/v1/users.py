from flask import current_app, jsonify, request
from flask_jwt_extended import jwt_required

from ...extensions import db
from ...models.team import Team
from ...models.user import User
from ...utils.decorators import get_current_user_or_401, role_required
from ...utils.pagination import parse_pagination
from ...utils.validation import (
    FULL_NAME_MAX,
    USER_ROLES,
    ValidationError,
    get_json_body,
    parse_int,
    validate_password,
    validate_text,
)
from . import api_v1


def _set_active(user, active):
    """Change is_active; deactivating also revokes every outstanding token."""
    if user.is_active and not active:
        user.token_version += 1
    user.is_active = active


def _active_admin_ids():
    """Ids of the active admins, row-locked until the transaction ends (Postgres)."""
    stmt = db.select(User.id).where(User.role == "admin", User.is_active.is_(True)).with_for_update()
    return set(db.session.execute(stmt).scalars())


def _last_admin_conflict(user, new_role, new_active):
    """
    A 409 response if the change would leave no active admin, else None.

    The check and the change share one transaction and the admin rows are locked
    (FOR UPDATE) first, so two admins demoting each other concurrently cannot both
    pass: the second waits, then sees the first's change and is refused. Locking
    first also means the target is read after any concurrent change.
    """
    if user.role != "admin" or not user.is_active:
        return None
    if new_role == "admin" and new_active:
        return None
    admins = _active_admin_ids()
    # Column read, not refresh(): the handler may already hold unsaved edits to this user.
    role, active = db.session.execute(db.select(User.role, User.is_active).where(User.id == user.id)).one()
    if role == "admin" and active and admins <= {user.id}:
        # Drop edits already made in this request (a rename, a password) and the row locks.
        db.session.rollback()
        return jsonify({"error": "Cannot remove the last active admin"}), 409
    return None


@api_v1.route("/users", methods=["GET"])
@jwt_required()
@role_required(["admin", "manager"])
def get_users():
    """
    Get all users (admin/manager only)
    ---
    tags:
      - Users
    security:
      - Bearer: []
    responses:
      200:
        description: List of users
    """
    page, per_page = parse_pagination(request.args)
    users = User.query.order_by(User.created_at.desc()).paginate(page=page, per_page=per_page, error_out=False)
    return (
        jsonify(
            {
                "users": [u.to_dict(include_email=True) for u in users.items],
                "total": users.total,
                "pages": users.pages,
                "current_page": users.page,
            }
        ),
        200,
    )


@api_v1.route("/users/<int:user_id>", methods=["GET"])
@jwt_required()
def get_user(user_id):
    """Get user by ID"""
    current_user, error_response = get_current_user_or_401()
    if error_response:
        return error_response
    current_user_id = current_user.id
    user = db.get_or_404(User, user_id)
    # Only include email for admins/managers or the user themselves
    include_email = current_user.role in ("admin", "manager") or current_user_id == user_id
    return jsonify(user.to_dict(include_email=include_email)), 200


@api_v1.route("/users/<int:user_id>", methods=["PUT"])
@jwt_required()
def update_user(user_id):
    """Update user profile"""
    current_user, error_response = get_current_user_or_401()
    if error_response:
        return error_response
    current_user_id = current_user.id
    user = db.get_or_404(User, user_id)

    # Users can only update themselves; admins can update anyone
    if current_user_id != user_id and current_user.role != "admin":
        return jsonify({"error": "Insufficient permissions"}), 403

    try:
        data = get_json_body(request, required=True)
        # Password changes here bypass /auth/register, so the policy is enforced
        # at this entry point too — otherwise it is trivially sidestepped.
        if "password" in data:
            validate_password(data["password"], current_app.config["MIN_PASSWORD_LENGTH"])
        if "full_name" in data:
            data["full_name"] = validate_text(
                data["full_name"], "full_name", FULL_NAME_MAX, required=False, allow_null=True
            )
    except ValidationError as e:
        return jsonify({"error": e.message}), 400

    if "full_name" in data:
        user.full_name = data["full_name"]

    if "password" in data:
        user.set_password(data["password"])
        # A new password ends every session opened with the old one, including the
        # caller's own when they change theirs: whoever held the old password (or a
        # stolen token) must not stay signed in. The user logs in again.
        user.token_version += 1

    # Only admins may change roles or active status
    if current_user.role == "admin":
        new_role, new_active = user.role, user.is_active
        if "role" in data:
            if data["role"] not in USER_ROLES:
                return (
                    jsonify({"error": f'Invalid role. Must be one of: {", ".join(USER_ROLES)}'}),
                    400,
                )
            new_role = data["role"]

        if "is_active" in data:
            if not isinstance(data["is_active"], bool):
                return jsonify({"error": "is_active must be a boolean"}), 400
            new_active = data["is_active"]

        conflict = _last_admin_conflict(user, new_role, new_active)
        if conflict:
            return conflict
        user.role = new_role
        if "is_active" in data:
            _set_active(user, new_active)

        if "team_id" in data:
            team_id = data["team_id"]
            if team_id is not None:
                # Validate team_id is an integer
                try:
                    team_id = parse_int(team_id, "team_id")
                except ValidationError as e:
                    return jsonify({"error": e.message}), 400

                team = db.session.get(Team, team_id)
                if not team:
                    return (
                        jsonify({"error": f"Team with id {team_id} does not exist"}),
                        400,
                    )
            user.team_id = team_id

    db.session.commit()
    return jsonify(user.to_dict(include_email=True)), 200


@api_v1.route("/users/<int:user_id>", methods=["DELETE"])
@jwt_required()
@role_required(["admin"])
def delete_user(user_id):
    """Deactivate a user (admin only) — soft delete"""
    user = db.get_or_404(User, user_id)
    conflict = _last_admin_conflict(user, user.role, False)
    if conflict:
        return conflict
    _set_active(user, False)
    db.session.commit()
    return jsonify({"message": "User deactivated"}), 200
