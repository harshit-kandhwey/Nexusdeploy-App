from datetime import timedelta

from flask import current_app, jsonify
from flask_jwt_extended import jwt_required

from ...extensions import db
from ...models.api_key import ApiKey
from ...models.types import utcnow
from ...models.user import User
from ...schemas import load_body
from ...schemas.api_keys import ApiKeyCreate
from ...services.api_keys import active_key_count, generate_key, hash_key
from ...utils.decorators import get_current_user_or_401, not_found
from ...utils.validation import ValidationError
from . import api_v1


@api_v1.route("/api-keys", methods=["POST"])
@jwt_required()
def create_api_key():
    """
    Create an API key (G6). The plaintext key is returned exactly once, in this response; it
    is never stored and cannot be recovered later, only revoked and replaced. Meant for a
    server-to-server integration, not a person's own use of the API. A "read" key can search and
    export tasks. A "write" key can also create tasks, comments and time entries and update tasks,
    within its owner's role and team; it cannot delete, or change anything else.
    ---
    tags:
      - API keys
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
          properties:
            name:
              type: string
            scope:
              type: string
              enum: [read, write]
              default: read
            expires_in_days:
              type: integer
              description: Days the key lives, 1 to API_KEY_MAX_DAYS (365); the default is API_KEY_DEFAULT_DAYS (90).
    responses:
      201:
        description: The key was created; "key" is shown only in this response
      400:
        description: expires_in_days is out of range
      409:
        description: The caller already holds the maximum number of active keys
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    data = load_body(ApiKeyCreate)
    days = data["expires_in_days"]
    if days is None:
        days = current_app.config["API_KEY_DEFAULT_DAYS"]
    maximum = current_app.config["API_KEY_MAX_DAYS"]
    if not 1 <= days <= maximum:
        raise ValidationError(f"expires_in_days must be between 1 and {maximum}")

    # Lock the owner's row so two simultaneous creates cannot both pass the count (no-op on SQLite).
    db.session.execute(db.select(User.id).where(User.id == user.id).with_for_update())
    limit = current_app.config["API_KEY_MAX_ACTIVE"]
    if active_key_count(user.id) >= limit:
        return jsonify({"error": f"You already have {limit} active API keys; revoke one first"}), 409
    plaintext = generate_key()

    key = ApiKey(
        user_id=user.id,
        name=data["name"],
        scope=data["scope"],
        key_hash=hash_key(plaintext),
        expires_at=utcnow() + timedelta(days=days),
        owner_token_version=user.token_version,
    )
    db.session.add(key)
    db.session.commit()

    body = key.to_dict()
    body["key"] = plaintext
    return jsonify(body), 201


@api_v1.route("/api-keys", methods=["GET"])
@jwt_required()
def list_api_keys():
    """
    List the caller's own API keys, including revoked ones (never the plaintext or hash).
    ---
    tags:
      - API keys
    security:
      - Bearer: []
    responses:
      200:
        description: The caller's API keys
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    keys = ApiKey.query.filter_by(user_id=user.id).order_by(ApiKey.created_at.desc()).all()
    return jsonify({"api_keys": [key.to_dict() for key in keys]}), 200


@api_v1.route("/api-keys/<int:api_key_id>", methods=["DELETE"])
@jwt_required()
def revoke_api_key(api_key_id):
    """
    Revoke an API key. Idempotent: revoking an already-revoked key is still 200. Only the key's
    own owner or an admin may revoke it.
    ---
    tags:
      - API keys
    security:
      - Bearer: []
    parameters:
      - name: api_key_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: Revoked (or already was)
      404:
        description: No such key, or not yours
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    key = db.get_or_404(ApiKey, api_key_id)
    if key.user_id != user.id and user.role != "admin":
        return not_found()

    if key.revoked_at is None:
        key.revoked_at = utcnow()
        db.session.commit()

    return jsonify(key.to_dict()), 200
