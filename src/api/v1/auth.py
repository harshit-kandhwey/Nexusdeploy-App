import hashlib
import math
import time

from flask import current_app, jsonify, request
from flask_jwt_extended import (
    create_access_token,
    create_refresh_token,
    decode_token,
    get_jwt,
    get_jwt_identity,
    jwt_required,
)
from sqlalchemy.exc import IntegrityError

from ... import extensions
from ...extensions import db, limiter
from ...models.audit_log import AuditLog
from ...models.types import utcnow
from ...models.user import User
from ...schemas import load_body
from ...schemas.auth import EmailOnly, Login, PasswordResetConfirm, Register, RegisterConfirm, TokenOnly
from ...services import account_tokens, lockout, sessions
from ...utils.decorators import get_current_user_or_401
from ...utils.validation import looks_like_username, read_json
from . import api_v1

REGISTER_UNAVAILABLE = "Email or username is not available"
REGISTER_ACCEPTED = "If the details are valid, an email with a link to finish creating the account has been sent"
# One registration email per address per this many seconds, so the endpoint cannot be used to flood a mailbox.
REGISTER_EMAIL_INTERVAL_SECONDS = 600
# ...and at most this many per address per interval whatever the user names, so a run of different names
# cannot flood the address either.
REGISTER_EMAILS_PER_ADDRESS = 3
# The user id queued for a reset request that matches no active account.
NO_ACCOUNT_ID = 0


def _revoke_token(payload):
    """Blocklist a decoded JWT until its own expiry.

    Keyed by jti with a TTL matching the token's remaining lifetime, so the
    entry evicts itself once the token would have expired anyway.
    """
    jti = payload["jti"]
    ttl = max(math.ceil(payload["exp"] - time.time()), 1)
    extensions.redis_client.setex(f"jti_blocklist:{jti}", ttl, "revoked")


def _queue_account_email(task_name, user_id):
    """
    Queue a password-reset or verification email. A broker failure is logged, not raised: the
    request that asked for it has already done its work, and a reset request must answer the
    same whether or not the address exists.
    """
    from ...tasks import email_tasks

    try:
        getattr(email_tasks, task_name).delay(user_id)
    except Exception:
        current_app.logger.exception("Could not queue %s for user %s", task_name, user_id)


def _first_in_interval(kind, email, qualifier=""):
    """
    True when no email of this kind went to this address (and, when given, this qualifier) in the last
    REGISTER_EMAIL_INTERVAL_SECONDS, and marks the interval started. The key holds a hash, never the address.
    Redis trouble means no limit, as for every other counter, so a failure here never stops the request.
    """
    try:
        client = extensions.redis_client
        fingerprint = hashlib.sha256(f"{email}\n{qualifier}".encode("utf-8")).hexdigest()[:32]
        if client is None:
            return True
        return bool(client.set(f"{kind}:{fingerprint}", "1", nx=True, ex=REGISTER_EMAIL_INTERVAL_SECONDS))
    except Exception:
        current_app.logger.warning("%s throttle unavailable; sending without it", kind)
        return True


# One script, so the three steps are a single atomic unit and no crash or interleaved request can split them:
#   1. the pair marker exists (an identical repeat): answer -1 and count nothing against the address;
#   2. otherwise count this request against the address, giving the counter its TTL together with the first
#      increment (and to a counter that has none, so a stale count can never block the address for good);
#   3. only when the count is within the ceiling, set the pair marker. A request the ceiling rejected leaves no
#      marker, so the same name is not held off after the ceiling window resets.
# Returns the count, or -1 for a repeat. KEYS: address counter, pair marker. ARGV: ceiling, interval seconds.
_REGISTER_SCRIPT = """
if redis.call('EXISTS', KEYS[2]) == 1 then
    return -1
end
local count = redis.call('INCR', KEYS[1])
if count == 1 or redis.call('TTL', KEYS[1]) < 0 then
    redis.call('EXPIRE', KEYS[1], ARGV[2])
end
if count <= tonumber(ARGV[1]) then
    redis.call('SET', KEYS[2], '1', 'EX', ARGV[2])
end
return count
"""


def _may_send_registration_email(email, username):
    """
    True when a registration email may go to this address for this user name now. An identical repeat inside the
    interval is refused and counts nothing; a different name counts against REGISTER_EMAILS_PER_ADDRESS per
    interval; only a request that passes both marks the pair. The keys hold hashes, never the address or the name.
    Redis trouble means no limit, as for every other counter, so a failure here never stops the request.
    """
    try:
        client = extensions.redis_client
        if client is None:
            return True
        pair = hashlib.sha256(f"{email}\n{username}".encode("utf-8")).hexdigest()[:32]
        address = hashlib.sha256(email.encode("utf-8")).hexdigest()[:32]
        count = int(
            client.eval(
                _REGISTER_SCRIPT,
                2,
                f"register_email:addr:{address}",
                f"register_email:{pair}",
                REGISTER_EMAILS_PER_ADDRESS,
                REGISTER_EMAIL_INTERVAL_SECONDS,
            )
        )
        return 0 < count <= REGISTER_EMAILS_PER_ADDRESS
    except Exception:
        current_app.logger.warning("register_email throttle unavailable; sending without it")
        return True


def _queue_registration_email(email, username, full_name):
    """
    Queue the reply to a registration request. Nothing here looks the address up (the worker does, and tells
    only the address's owner), so the request answers the same, in the same time, whatever exists.
    A broker failure is logged, not raised, for the same reason.
    """
    from ...tasks import email_tasks

    # One email per address and user name per interval, and at most a ceiling per address whatever the names: a
    # different name is a different request, so a first requester cannot silence the address's owner by
    # registering a name of their own choosing.
    if not _may_send_registration_email(email, username):
        return
    try:
        email_tasks.send_registration_email.delay(email, username, full_name)
    except Exception:
        current_app.logger.exception("Could not queue the registration email")


@api_v1.route("/auth/register", methods=["POST"])
@limiter.limit("5 per hour")
def register():
    """
    Start a registration: the address is sent a link, and the account is created when the link is used
    ---
    tags:
      - Authentication
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - email
            - username
          properties:
            email:
              type: string
            username:
              type: string
            full_name:
              type: string
    responses:
      202:
        description: Accepted, whether or not the address or name is in use; the address is emailed what to do next
      400:
        description: Validation error
    """
    data = load_body(Register)
    _queue_registration_email(data["email"], data["username"], data["full_name"])
    return jsonify({"message": REGISTER_ACCEPTED}), 202


@api_v1.route("/auth/register/confirm", methods=["POST"])
@limiter.limit("10 per hour")
def register_confirm():
    """
    Create the account from the emailed token and choose its password

    The token proves the address belongs to whoever holds it, so the account is created verified. It is
    refused once the account exists, and if the user name was taken in the meantime.
    ---
    tags:
      - Authentication
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - token
            - password
          properties:
            token:
              type: string
            password:
              type: string
    responses:
      201:
        description: User created successfully
      400:
        description: Invalid or expired token, or a password that fails the policy
      409:
        description: Email or username is not available
    """
    data = load_body(RegisterConfirm)
    claims = account_tokens.registration_from_token(data["token"])
    if claims is None:
        return jsonify({"error": "Invalid or expired token"}), 400
    email, username, full_name = claims

    # Compared case-insensitively: rows written before identifiers were lowercased may still be mixed case.
    taken = db.or_(db.func.lower(User.email) == email, db.func.lower(User.username) == username)
    if User.query.filter(taken).first():
        return jsonify({"error": REGISTER_UNAVAILABLE}), 409

    user = User(email=email, username=username, full_name=full_name, email_verified_at=utcnow())
    user.set_password(data["password"])

    db.session.add(user)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": REGISTER_UNAVAILABLE}), 409

    audit = AuditLog(
        user_id=user.id,
        action="created",
        entity_type="user",
        entity_id=user.id,
        ip_address=request.remote_addr,
        user_agent=request.user_agent.string,
    )
    db.session.add(audit)
    db.session.commit()

    return (
        jsonify(
            {
                "message": "User created successfully",
                "user": user.to_dict(include_email=True),
            }
        ),
        201,
    )


@api_v1.route("/auth/login", methods=["POST"])
@limiter.limit("10 per minute")
def login():
    """
    Login and get JWT tokens
    ---
    tags:
      - Authentication
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - username
            - password
          properties:
            username:
              type: string
            password:
              type: string
    responses:
      200:
        description: Login successful
      401:
        description: Invalid credentials
      400:
        description: Missing or invalid field
    """
    data = load_body(Login)

    name = lockout.name_key(data["username"])
    config = current_app.config

    # Checked before the password: a correct guess after the lock starts must gain nothing.
    # The same for a real and an unknown username, so this does not reveal which exist.
    locked_for = lockout.seconds_locked(name, request.remote_addr, current_app.logger)
    if locked_for:
        response = jsonify({"error": "Too many failed login attempts. Try again later.", "retry_after": locked_for})
        response.status_code = 429
        response.headers["Retry-After"] = str(locked_for)
        return response

    user = User.query.filter(db.func.lower(User.username) == name).first()

    # An unknown username still costs a full password check, so timing does not reveal it.
    password_ok = user.check_password(data["password"]) if user else User.burn_password_check(data["password"])

    if not password_ok:
        # What was typed is kept only when it has the shape of a user name: the field is where a person who
        # pasted their password in the wrong box (spaces, punctuation) would otherwise leave it in the audit log.
        typed_name = data["username"] if looks_like_username(data["username"]) else "(not a user name)"
        # Audit failed attempts too — a trail that only records successes cannot
        # evidence a brute-force attempt. user_id is nullable, but entity_id is
        # NOT NULL, so an unknown username uses 0 as the "no such user" sentinel
        # and the attempted name is preserved in `changes` for forensics.
        # The submitted password is never recorded.
        audit = AuditLog(
            user_id=user.id if user else None,
            action="login_failed",
            entity_type="auth",
            entity_id=user.id if user else 0,
            changes={"username": typed_name},
            ip_address=request.remote_addr,
            user_agent=request.user_agent.string,
        )
        db.session.add(audit)
        newly_locked = lockout.register_failure(
            name,
            request.remote_addr,
            (config["LOGIN_LOCKOUT_THRESHOLD"], config["LOGIN_LOCKOUT_NAME_THRESHOLD"]),
            config["LOGIN_LOCKOUT_BASE_SECONDS"],
            config["LOGIN_LOCKOUT_MAX_SECONDS"],
            current_app.logger,
        )
        if newly_locked:
            db.session.add(
                AuditLog(
                    user_id=user.id if user else None,
                    action="login_locked",
                    entity_type="auth",
                    entity_id=user.id if user else 0,
                    changes={"username": typed_name, "locked_seconds": newly_locked},
                    ip_address=request.remote_addr,
                    user_agent=request.user_agent.string,
                )
            )
        db.session.commit()
        return jsonify({"error": "Invalid credentials"}), 401

    if not user.is_active:
        return jsonify({"error": "Account is disabled"}), 403

    lockout.reset(name, request.remote_addr, current_app.logger)

    # Every login starts a token family; see services/sessions.py.
    claims = {"tv": user.token_version, "fid": sessions.new_family_id()}
    access_token = create_access_token(identity=str(user.id), additional_claims=claims)
    refresh_token = create_refresh_token(identity=str(user.id), additional_claims=claims)

    audit = AuditLog(
        user_id=user.id,
        action="login",
        entity_type="auth",
        entity_id=user.id,
        ip_address=request.remote_addr,
        user_agent=request.user_agent.string,
    )
    db.session.add(audit)
    db.session.commit()

    return (
        jsonify(
            {
                "access_token": access_token,
                "refresh_token": refresh_token,
                "user": user.to_dict(include_email=True),
            }
        ),
        200,
    )


@api_v1.route("/auth/refresh", methods=["POST"])
@jwt_required(refresh=True)
def refresh():
    """
    Exchange a refresh token for a new access token and a new refresh token

    A refresh token works once. The response carries its replacement, which the client
    must use next; presenting a consumed refresh token again revokes every token from
    that login.
    ---
    tags:
      - Authentication
    security:
      - Bearer: []
    responses:
      200:
        description: Token refreshed
      403:
        description: Account disabled
    """
    user_id = int(get_jwt_identity())
    user = db.session.get(User, user_id)
    if not user or not user.is_active:
        return jsonify({"error": "Account is disabled"}), 403

    payload = get_jwt()
    # Tokens issued before rotation existed have no family; this refresh starts one.
    fid = payload.get("fid") or sessions.new_family_id()
    if not sessions.claim_refresh(payload, fid):
        # A concurrent request consumed this token first: a replay, or a double click.
        reuse = sessions.handle_reuse(payload, current_app.config["REFRESH_REUSE_GRACE_SECONDS"])
        if reuse and reuse[1]:
            sessions.record_reuse(user_id)
        return jsonify({"msg": "Token has been revoked"}), 401
    _revoke_token(payload)

    claims = {"tv": user.token_version, "fid": fid}
    return (
        jsonify(
            {
                "access_token": create_access_token(identity=str(user_id), additional_claims=claims),
                "refresh_token": create_refresh_token(identity=str(user_id), additional_claims=claims),
            }
        ),
        200,
    )


@api_v1.route("/auth/logout", methods=["POST"])
@jwt_required()
def logout():
    """
    Revoke the current session's tokens

    Always revokes the access token presented on this request. If the client
    also sends its refresh token in the body as ``refresh_token``, that token is
    revoked too — otherwise the long-lived refresh token would survive logout
    and could mint fresh access tokens after the user "logged out".
    ---
    tags:
      - Authentication
    security:
      - Bearer: []
    parameters:
      - name: body
        in: body
        required: false
        schema:
          type: object
          properties:
            refresh_token:
              type: string
    responses:
      200:
        description: Logged out successfully
      400:
        description: Malformed refresh token
    """
    # get_json returns the parsed value as-is for valid non-object JSON (e.g.
    # [] or "token"), so guard the type before calling .get() to avoid a 500.
    body = read_json(request) or {}
    if not isinstance(body, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400
    refresh_token = body.get("refresh_token")

    # Validate the optional refresh token up front, but a bad one must NOT stop
    # us from revoking the caller's own access token — logout always ends the
    # presented session. A refresh token is only revoked when it decodes AND
    # belongs to the caller (an access token or another user's token is
    # rejected without being revoked).
    refresh_payload = None
    refresh_invalid = False
    if refresh_token:
        try:
            decoded = decode_token(refresh_token)
        except Exception:
            decoded = None
        if decoded and decoded.get("type") == "refresh" and decoded.get("sub") == get_jwt_identity():
            refresh_payload = decoded
        else:
            refresh_invalid = True

    try:
        _revoke_token(get_jwt())
        if refresh_payload:
            _revoke_token(refresh_payload)
    except Exception:
        current_app.logger.exception("Failed to revoke JWT")
        return jsonify({"error": "Logout temporarily unavailable"}), 503

    # Ending the session ends the whole family, so a copy of the refresh token that the client
    # did not send (or did not have) cannot outlive the logout.
    fid = get_jwt().get("fid")
    if fid:
        try:
            sessions.revoke_family(fid, int(current_app.config["JWT_REFRESH_TOKEN_EXPIRES"].total_seconds()))
        except Exception:
            current_app.logger.exception("Failed to revoke the token family on logout")
            return jsonify({"error": "Logout temporarily unavailable"}), 503

    if refresh_invalid:
        return jsonify({"error": "Invalid refresh token"}), 400

    return jsonify({"message": "Logged out successfully"}), 200


@api_v1.route("/auth/me", methods=["GET"])
@jwt_required()
def get_current_user():
    """
    Get current user info
    ---
    tags:
      - Authentication
    security:
      - Bearer: []
    responses:
      200:
        description: Current user details
      403:
        description: Account disabled
    """
    # get_current_user_or_401 rejects disabled accounts (403) — a token minted
    # before the account was deactivated must not keep working.
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response
    return jsonify(user.to_dict(include_email=True)), 200


@api_v1.route("/auth/password-reset/request", methods=["POST"])
@limiter.limit("5 per hour")
def request_password_reset():
    """
    Ask for a password-reset email

    Always answers 202, whether or not the address belongs to an account, so this
    cannot be used to find out who is registered.
    ---
    tags:
      - Authentication
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - email
          properties:
            email:
              type: string
    responses:
      202:
        description: Accepted; an email is sent if the address has an active account
      400:
        description: Validation error
    """
    data = load_body(EmailOnly)
    user = User.query.filter(db.func.lower(User.email) == data["email"]).first()
    # One task per request whatever the address, so the work does not differ between a registered
    # address and any other. Id 0 is never a real user and the task does nothing for it. Per address and
    # interval the mail goes out once, known or not (the throttle keys on what was typed, so it reveals nothing):
    # the per-client limit alone lets many clients fill one mailbox.
    if _first_in_interval("reset_email", data["email"]):
        _queue_account_email("send_password_reset_email", user.id if user and user.is_active else NO_ACCOUNT_ID)
    return jsonify({"message": "If that address has an account, a reset email is on its way"}), 202


@api_v1.route("/auth/password-reset/confirm", methods=["POST"])
@limiter.limit("10 per hour")
def confirm_password_reset():
    """
    Set a new password with a token from the reset email

    A token works once: it is bound to the current password, so it stops working as soon as
    the password changes. Every session opened with the old password is ended, and a login
    lockout on the account is cleared.
    ---
    tags:
      - Authentication
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - token
            - password
          properties:
            token:
              type: string
            password:
              type: string
    responses:
      200:
        description: Password changed
      400:
        description: Invalid or expired token, or a password that fails the policy
    """
    data = load_body(PasswordResetConfirm)
    user = account_tokens.user_for_password_reset_token(data["token"], db.session)
    if user is None or not user.is_active:
        return jsonify({"error": "Invalid or expired token"}), 400

    user.set_password(data["password"])
    user.token_version += 1
    # The token came to the address, so using it also proves the address is theirs.
    if user.email_verified_at is None:
        user.email_verified_at = utcnow()
    db.session.add(
        AuditLog(
            user_id=user.id,
            action="password_reset",
            entity_type="user",
            entity_id=user.id,
            ip_address=request.remote_addr,
            user_agent=request.user_agent.string,
        )
    )
    db.session.commit()
    lockout.reset(lockout.name_key(user.username), request.remote_addr, current_app.logger)
    return jsonify({"message": "Password changed"}), 200


@api_v1.route("/auth/verify-email/request", methods=["POST"])
@limiter.limit("5 per hour")
@jwt_required()
def request_email_verification():
    """
    Send the current user another verification email
    ---
    tags:
      - Authentication
    security:
      - Bearer: []
    responses:
      202:
        description: Accepted
      200:
        description: The address is already verified
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response
    if user.email_verified_at is not None:
        return jsonify({"message": "Email already verified"}), 200
    _queue_account_email("send_verification_email", user.id)
    return jsonify({"message": "Verification email sent"}), 202


@api_v1.route("/auth/verify-email/confirm", methods=["POST"])
@limiter.limit("10 per hour")
def confirm_email_verification():
    """
    Mark an address verified with a token from the verification email

    The token is the credential, so no login is needed. It works once: after the address is verified the
    same token is refused.
    ---
    tags:
      - Authentication
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - token
          properties:
            token:
              type: string
    responses:
      200:
        description: Email verified
      400:
        description: Invalid, expired or already used token
    """
    data = load_body(TokenOnly)
    user = account_tokens.user_for_email_verification_token(data["token"], db.session)
    if user is None:
        return jsonify({"error": "Invalid or expired token"}), 400
    if user.email_verified_at is None:
        user.email_verified_at = utcnow()
        db.session.add(
            AuditLog(
                user_id=user.id,
                action="email_verified",
                entity_type="user",
                entity_id=user.id,
                ip_address=request.remote_addr,
                user_agent=request.user_agent.string,
            )
        )
        db.session.commit()
    return jsonify({"message": "Email verified"}), 200
