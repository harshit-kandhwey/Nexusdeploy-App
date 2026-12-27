import secrets

from flask import g, jsonify, request
from flask_jwt_extended import get_jwt_identity, jwt_required
from sqlalchemy.exc import IntegrityError

from ...extensions import db, limiter
from ...models.audit_log import NOTE_REMOVED, AuditLog
from ...models.notification import Notification
from ...models.preload import comments_to_dicts, tasks_to_dicts, time_entries_to_dicts
from ...models.team import Team
from ...models.time_entry import TimeEntry
from ...models.user import User
from ...schemas import load_body
from ...schemas.users import AdminUserUpdate, UserUpdate
from ...utils.decorators import get_current_user_or_401, not_found, role_required
from ...utils.etag import compute_etag, if_match_mismatch
from ...utils.pagination import cursor_paginate, encode_cursor, parse_pagination
from ...utils.validation import ERASED_EMAIL_DOMAIN, read_json
from . import api_v1

# What a profile update records in the audit log: who a user is and what they may do, never the password.
# Personal data that erasure removes from the user. The audit row says the field changed, never its value, or the
# trail would keep what the erasure took out.
PERSONAL_FIELDS = ("full_name",)

AUDITED_PROFILE_FIELDS = (
    "full_name",
    "role",
    "is_active",
    "team_id",
    "notify_email_on_assignment",
    "notify_email_on_comment",
    "notify_email_on_due_soon",
    "notify_email_on_overdue",
    "notify_email_on_mention",
)


def _detach_from_tasks(user):
    """
    Remove the user's watches and unassign their tasks, auditing each unassignment.

    Called when a user leaves a team or is deactivated: a watch or an assignment would
    otherwise keep delivering the old team's task titles and comment text to them.
    """
    actor_id = int(get_jwt_identity())
    for task in list(user.assigned_tasks):
        task.assignee_id = None
        db.session.add(
            AuditLog(
                user_id=actor_id,
                action="unassigned",
                entity_type="task",
                entity_id=task.id,
                changes={"assignee_id": [user.id, None]},
                ip_address=request.remote_addr,
            )
        )
    user.watched_tasks = []


def _set_active(user, active):
    """Change is_active; deactivating also revokes every outstanding token and detaches the user from tasks."""
    if user.is_active and not active:
        user.token_version += 1
        _detach_from_tasks(user)
    user.is_active = active


def _active_admin_ids():
    """Ids of the active admins, row-locked until the transaction ends (Postgres)."""
    stmt = db.select(User.id).where(User.role == "admin", User.is_active.is_(True)).order_by(User.id).with_for_update()
    # No autoflush: writing the request's unsaved edits first would lock the target ahead of the other admins, and
    # a request locking them in id order could then deadlock with this one.
    with db.session.no_autoflush:
        return set(db.session.execute(stmt).scalars())


def _lock_for_precondition(user):
    """
    Row-lock the user ahead of the If-Match check and re-read the row, so the check sees the committed state.

    An admin's row is locked together with the other active admins, in id order: _last_admin_conflict may lock
    them all later, and two requests each holding one admin while waiting for the other would deadlock.
    FOR NO KEY UPDATE, so that rows referring to these users (audit entries, assignments) are not blocked.
    """
    rows = User.id == user.id
    if user.role == "admin":
        rows = db.or_(rows, db.and_(User.role == "admin", User.is_active.is_(True)))
    db.session.execute(db.select(User.id).where(rows).order_by(User.id).with_for_update(key_share=True))
    db.session.refresh(user)


def _user_response(user, include_email):
    response = jsonify(user.to_dict(include_email=include_email))
    response.headers["ETag"] = compute_etag(user)
    return response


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
    parameters:
      - name: cursor
        in: query
        type: string
        description: Opt-in keyset pagination (G7), same contract as GET /tasks.
    responses:
      200:
        description: List of users
      400:
        description: cursor is not a valid token
    """
    current_user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    query = User.query
    if current_user.role != "admin":
        # A manager sees their own team; with no team there is no one to list.
        query = (
            query.filter(User.team_id == current_user.team_id)
            if current_user.team_id
            else query.filter(User.id.is_(None))
        )

    page, per_page = parse_pagination(request.args)

    cursor_param = request.args.get("cursor")
    if cursor_param:
        items, next_cursor, error_message = cursor_paginate(query, User, cursor_param, per_page)
        if error_message:
            return jsonify({"error": error_message}), 400
        return (
            jsonify({"users": [u.to_dict(include_email=True) for u in items], "next_cursor": next_cursor}),
            200,
        )

    users = query.order_by(User.created_at.desc(), User.id.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    next_cursor = None
    if users.items and users.has_next:
        last = users.items[-1]
        next_cursor = encode_cursor(last.created_at, last.id)

    return (
        jsonify(
            {
                "users": [u.to_dict(include_email=True) for u in users.items],
                "total": users.total,
                "pages": users.pages,
                "current_page": users.page,
                "next_cursor": next_cursor,
            }
        ),
        200,
    )


@api_v1.route("/users/<int:user_id>", methods=["GET"])
@jwt_required()
def get_user(user_id):
    """
    Get user by ID
    ---
    tags:
      - Users
    security:
      - Bearer: []
    parameters:
      - name: user_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: The user, with their ETag
      404:
        description: No such record, or it belongs to another team
    """
    current_user, error_response = get_current_user_or_401()
    if error_response:
        return error_response
    current_user_id = current_user.id
    user = db.get_or_404(User, user_id)
    # Admins read anyone; everyone else reads themselves and the members of their own team.
    own_team = current_user.team_id is not None and user.team_id == current_user.team_id
    if current_user.role != "admin" and current_user_id != user_id and not own_team:
        return not_found()
    # Only include email for admins/managers or the user themselves
    include_email = current_user.role in ("admin", "manager") or current_user_id == user_id
    return _user_response(user, include_email), 200


def _is_not_a_password_change():
    """The limit below is for password changes only; any other profile edit is exempt from it."""
    body = read_json(request)
    return not (isinstance(body, dict) and "password" in body)


def _password_check_failed(response):
    """Only a wrong current_password uses up the budget: a correct one, or no guess at all, costs nothing."""
    return bool(g.get("password_check_failed"))


# Ten wrong current_password guesses an hour per user, then password changes are refused (429) until the hour is over.
@api_v1.route("/users/<int:user_id>", methods=["PUT"])
@jwt_required()
@limiter.limit("10 per hour", exempt_when=_is_not_a_password_change, deduct_when=_password_check_failed)
def update_user(user_id):
    """
    Update user profile (role, is_active and team_id are applied for an admin only)
    ---
    tags:
      - Users
    security:
      - Bearer: []
    parameters:
      - name: user_id
        in: path
        type: integer
        required: true
      - name: If-Match
        in: header
        type: string
        required: false
        description: The user's current ETag (from GET). A mismatch means they changed since you read it.
      - name: body
        in: body
        required: true
        schema:
          type: object
          properties:
            password:
              type: string
            current_password:
              type: string
            full_name:
              type: string
              maxLength: 200
              x-nullable: true
            notify_email_on_assignment:
              type: boolean
            notify_email_on_comment:
              type: boolean
            notify_email_on_due_soon:
              type: boolean
            notify_email_on_overdue:
              type: boolean
            notify_email_on_mention:
              type: boolean
            role:
              type: string
              enum: [admin, manager, developer]
            is_active:
              type: boolean
            team_id:
              type: integer
              x-nullable: true
    responses:
      200:
        description: User updated
      400:
        description: Validation error, or a wrong current_password
      403:
        description: Another user's profile, or another admin's password
      404:
        description: No such user
      409:
        description: The change would leave no active admin
      412:
        description: If-Match did not match the user's current ETag
    """
    current_user, error_response = get_current_user_or_401()
    if error_response:
        return error_response
    current_user_id = current_user.id

    # Users can only update themselves; admins can update anyone. Decided on the ids alone, before the row is
    # looked up, so another user's id answers the same 403 whether or not that user exists.
    if current_user_id != user_id and current_user.role != "admin":
        return jsonify({"error": "Insufficient permissions"}), 403
    user = db.get_or_404(User, user_id)

    # Only after the permission check, so a caller who may not edit this user neither locks the row nor learns
    # anything from a 412. Without the header nothing is locked here.
    if "If-Match" in request.headers:
        _lock_for_precondition(user)
        if if_match_mismatch(request, user):
            return jsonify({"error": "If-Match did not match the current version of this user"}), 412

    # Password changes here bypass /auth/register, so the schema applies the same policy. Only an
    # admin's body is checked for role, is_active and team_id; for anyone else they are ignored.
    data = load_body(AdminUserUpdate if current_user.role == "admin" else UserUpdate, partial=True)

    before = {field: getattr(user, field) for field in AUDITED_PROFILE_FIELDS}

    if "full_name" in data:
        user.full_name = data["full_name"]

    if "notify_email_on_assignment" in data:
        user.notify_email_on_assignment = data["notify_email_on_assignment"]

    if "notify_email_on_comment" in data:
        user.notify_email_on_comment = data["notify_email_on_comment"]

    if "notify_email_on_due_soon" in data:
        user.notify_email_on_due_soon = data["notify_email_on_due_soon"]

    if "notify_email_on_overdue" in data:
        user.notify_email_on_overdue = data["notify_email_on_overdue"]

    if "notify_email_on_mention" in data:
        user.notify_email_on_mention = data["notify_email_on_mention"]

    if "password" in data:
        if current_user.id == user.id:
            # A stolen access token alone must not be enough to take over the account.
            if not user.check_password(data.get("current_password") or ""):
                db.session.rollback()
                # Recorded and counted: a stolen access token alone can otherwise guess the password at leisure.
                g.password_check_failed = True
                db.session.add(
                    AuditLog(
                        user_id=current_user_id,
                        action="password_change_failed",
                        entity_type="user",
                        entity_id=user_id,
                        changes={},
                        ip_address=request.remote_addr,
                    )
                )
                db.session.commit()
                return jsonify({"error": "current_password is required and must be correct"}), 400
        else:
            # Only an admin reaches this branch. Another admin's password changes through the reset email.
            if user.role == "admin":
                db.session.rollback()
                return jsonify({"error": "An admin's password is changed through the password-reset email"}), 403
            db.session.add(
                AuditLog(
                    user_id=current_user.id,
                    action="password_set",
                    entity_type="user",
                    entity_id=user.id,
                    changes={},
                    ip_address=request.remote_addr,
                )
            )
        user.set_password(data["password"])
        # A new password ends every session opened with the old one, including the
        # caller's own when they change theirs: whoever held the old password (or a
        # stolen token) must not stay signed in. The user logs in again.
        user.token_version += 1

    # Only admins may change roles or active status
    if current_user.role == "admin":
        new_role, new_active = user.role, user.is_active
        if "role" in data:
            new_role = data["role"]

        if "is_active" in data:
            new_active = data["is_active"]

        # A team that does not exist is refused before the admin rows are locked below.
        if data.get("team_id") is not None and not db.session.get(Team, data["team_id"]):
            return jsonify({"error": f"Team with id {data['team_id']} does not exist"}), 400

        conflict = _last_admin_conflict(user, new_role, new_active)
        if conflict:
            return conflict
        user.role = new_role
        if "is_active" in data:
            _set_active(user, new_active)

        if "team_id" in data:
            team_id = data["team_id"]
            if team_id != user.team_id:
                _detach_from_tasks(user)
            user.team_id = team_id

    changes = {
        f: ({"changed": True} if f in PERSONAL_FIELDS else {"old": old, "new": getattr(user, f)})
        for f, old in before.items()
        if getattr(user, f) != old
    }
    if changes:
        db.session.add(
            AuditLog(
                user_id=current_user.id,
                action="updated",
                entity_type="user",
                entity_id=user.id,
                changes=changes,
                ip_address=request.remote_addr,
            )
        )
    db.session.commit()
    return _user_response(user, include_email=True), 200


def _scrub_notes_from_audit(user):
    """Old and deleted notes of the user's time entries live on only in the trail; current ones stay, as content."""
    rows = AuditLog.query.filter(
        AuditLog.entity_type == "time_entry", AuditLog.changes["user_id"].as_integer() == user.id
    )
    for row in rows:
        if "note" in row.changes:
            row.changes = {**row.changes, "note": NOTE_REMOVED}


def _scrub_personal_values_from_audit(user):
    """Profile-update rows written before personal values stopped being recorded may still hold the old name."""
    rows = AuditLog.query.filter_by(entity_type="user", entity_id=user.id, action="updated").all()
    for row in rows:
        if row.changes and any(field in row.changes for field in PERSONAL_FIELDS):
            row.changes = {
                key: ({"changed": True} if key in PERSONAL_FIELDS else value) for key, value in row.changes.items()
            }


@api_v1.route("/users/<int:user_id>", methods=["DELETE"])
@jwt_required()
@role_required(["admin"])
def delete_user(user_id):
    """
    Deactivate a user (admin only, soft delete)
    ---
    tags:
      - Users
    security:
      - Bearer: []
    parameters:
      - name: user_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: User deactivated
      403:
        description: Not an admin
      404:
        description: No such user
      409:
        description: The last active admin
    """
    user = db.get_or_404(User, user_id)
    conflict = _last_admin_conflict(user, user.role, False)
    if conflict:
        return conflict
    was_active = user.is_active
    _set_active(user, False)
    if was_active:
        db.session.add(
            AuditLog(
                user_id=int(get_jwt_identity()),
                action="deactivated",
                entity_type="user",
                entity_id=user.id,
                changes={},
                ip_address=request.remote_addr,
            )
        )
    db.session.commit()
    return jsonify({"message": "User deactivated"}), 200


@api_v1.route("/users/<int:user_id>/export", methods=["GET"])
@jwt_required()
def export_user_data(user_id):
    """
    Export a user's personal data (GDPR data portability): profile, tasks created and
    assigned, comments, watched tasks, notifications, and logged time. Self or admin only.
    ---
    tags:
      - Users
    security:
      - Bearer: []
    parameters:
      - name: user_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: The user's own data across every resource that references them
      404:
        description: User not found, or not this user and not an admin (the same answer, so ids cannot be probed)
    """
    current_user, error_response = get_current_user_or_401()
    if error_response:
        return error_response
    user = db.get_or_404(User, user_id)

    if current_user.id != user_id and current_user.role != "admin":
        return not_found()

    notifications = Notification.query.filter_by(user_id=user.id).all()
    time_entries = TimeEntry.query.filter_by(user_id=user.id).all()

    return (
        jsonify(
            {
                "profile": user.to_dict(include_email=True),
                "created_tasks": tasks_to_dicts(user.created_tasks),
                "assigned_tasks": tasks_to_dicts(user.assigned_tasks),
                "comments": comments_to_dicts(user.comments),
                "watched_tasks": tasks_to_dicts(user.watched_tasks),
                "notifications": [n.to_dict() for n in notifications],
                "time_entries": time_entries_to_dicts(time_entries),
            }
        ),
        200,
    )


@api_v1.route("/users/<int:user_id>/erase", methods=["POST"])
@jwt_required()
def erase_user(user_id):
    """
    Erase a user's personal data (GDPR right to erasure): replaces email, username and
    full_name with an anonymised placeholder, makes the password unusable, ends every token and
    API key, and deactivates the account. Self or admin only.
    Idempotent. Content the user created (tasks, comments) is not deleted, matching the "no
    hard delete" choice already made for tasks and teams — it stays, attributed to the erased
    placeholder identity instead of cascading a delete through a team's other data.
    ---
    tags:
      - Users
    security:
      - Bearer: []
    parameters:
      - name: user_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: User erased (or already was)
      404:
        description: User not found, or not this user and not an admin (the same answer, so ids cannot be probed)
      409:
        description: Erasing would leave no active admin
    """
    current_user, error_response = get_current_user_or_401()
    if error_response:
        return error_response
    user = db.get_or_404(User, user_id)

    if current_user.id != user_id and current_user.role != "admin":
        return not_found()

    placeholder_email = f"erased-user-{user.id}@{ERASED_EMAIL_DOMAIN}"
    if user.is_erased:
        # An account erased before the audit scrub existed may still have rows holding its old name.
        _scrub_personal_values_from_audit(user)
        _scrub_notes_from_audit(user)
        db.session.commit()
        return jsonify({"message": "Already erased"}), 200

    conflict = _last_admin_conflict(user, user.role, False)
    if conflict:
        return conflict

    user.email = placeholder_email
    user.username = f"erased-user-{user.id}"
    try:
        db.session.flush()
    except IntegrityError:
        # Only a row written before these names were reserved can hold the placeholder; nothing was changed.
        db.session.rollback()
        return jsonify({"error": "The account could not be erased because its placeholder name is taken"}), 409
    user.full_name = None
    user.email_verified_at = None
    # An unusable password: a hash of a random secret nobody holds. Bumped explicitly because
    # _set_active only moves token_version on the active-to-inactive step, and an already
    # deactivated user may still hold tokens or API keys.
    user.set_password(secrets.token_urlsafe(32))
    user.token_version += 1
    _set_active(user, False)

    _scrub_personal_values_from_audit(user)
    _scrub_notes_from_audit(user)

    db.session.add(
        AuditLog(
            user_id=current_user.id,
            action="erased",
            entity_type="user",
            entity_id=user.id,
            changes={},
            ip_address=request.remote_addr,
        )
    )
    db.session.commit()
    return jsonify({"message": "User erased"}), 200
