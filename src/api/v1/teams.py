from flask import jsonify, request
from flask_jwt_extended import get_jwt_identity, jwt_required
from sqlalchemy.exc import IntegrityError

from ...extensions import db
from ...models.audit_log import AuditLog
from ...models.preload import teams_to_dicts
from ...models.team import Team
from ...schemas import load_body
from ...schemas.teams import TeamCreate, TeamUpdate
from ...utils.decorators import get_current_user_or_401, not_found, role_required
from ...utils.pagination import cursor_paginate, encode_cursor, parse_pagination
from . import api_v1


def _audit(team, action, changes):
    db.session.add(
        AuditLog(
            user_id=int(get_jwt_identity()),
            action=action,
            entity_type="team",
            entity_id=team.id,
            changes=changes,
            ip_address=request.remote_addr,
        )
    )


@api_v1.route("/teams", methods=["GET"])
@jwt_required()
def get_teams():
    """
    Get all teams
    ---
    tags:
      - Teams
    security:
      - Bearer: []
    parameters:
      - name: cursor
        in: query
        type: string
        description: Opt-in keyset pagination (G7), same contract as GET /tasks.
    responses:
      200:
        description: List of teams
      400:
        description: cursor is not a valid token
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    query = Team.query
    if user.role != "admin":
        # Everyone else sees only their own team. A primary key is never NULL, so with no team nothing matches.
        query = query.filter(Team.id == user.team_id)

    page, per_page = parse_pagination(request.args)

    cursor_param = request.args.get("cursor")
    if cursor_param:
        items, next_cursor, error_message = cursor_paginate(query, Team, cursor_param, per_page)
        if error_message:
            return jsonify({"error": error_message}), 400
        return jsonify({"teams": teams_to_dicts(items), "next_cursor": next_cursor}), 200

    teams = query.order_by(Team.created_at.desc(), Team.id.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    next_cursor = None
    if teams.items and teams.has_next:
        last = teams.items[-1]
        next_cursor = encode_cursor(last.created_at, last.id)

    return (
        jsonify(
            {
                "teams": teams_to_dicts(teams.items),
                "total": teams.total,
                "pages": teams.pages,
                "current_page": teams.page,
                "next_cursor": next_cursor,
            }
        ),
        200,
    )


@api_v1.route("/teams/<int:team_id>", methods=["GET"])
@jwt_required()
def get_team(team_id):
    """
    Get team by ID
    ---
    tags:
      - Teams
    security:
      - Bearer: []
    parameters:
      - name: team_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: The team
      404:
        description: No such record, or it belongs to another team
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    team = db.get_or_404(Team, team_id)
    if user.role != "admin" and team.id != user.team_id:
        return not_found()
    return jsonify(team.to_dict()), 200


@api_v1.route("/teams", methods=["POST"])
@jwt_required()
@role_required(["admin"])
def create_team():
    """
    Create a new team (admin only)
    ---
    tags:
      - Teams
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
            description:
              type: string
    responses:
      201:
        description: Team created
      400:
        description: Validation error
      409:
        description: Team name already exists
    """
    data = load_body(TeamCreate)

    team = Team(name=data["name"], description=data["description"])
    db.session.add(team)
    try:
        db.session.flush()  # assigns team.id and surfaces a duplicate name before the audit row is added
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Team name already exists"}), 409
    _audit(team, "created", {"name": team.name})
    db.session.commit()
    return jsonify(team.to_dict()), 201


@api_v1.route("/teams/<int:team_id>", methods=["PUT"])
@jwt_required()
@role_required(["admin"])
def update_team(team_id):
    """
    Update team (admin only)
    ---
    tags:
      - Teams
    security:
      - Bearer: []
    parameters:
      - name: team_id
        in: path
        type: integer
        required: true
      - name: body
        in: body
        required: true
        schema:
          type: object
          properties:
            name:
              type: string
              maxLength: 100
              minLength: 1
            description:
              type: string
              maxLength: 10000
              x-nullable: true
            status:
              type: string
              enum: [active, archived]
    responses:
      200:
        description: Team updated
      400:
        description: Validation error
      403:
        description: Not an admin
      404:
        description: No such team
      409:
        description: Team name already exists
    """
    team = db.get_or_404(Team, team_id)

    data = load_body(TeamUpdate, partial=True)

    # Validate name uniqueness if name is being updated
    if "name" in data:
        # Case-insensitive, like the unique index on lower(name): "Alpha" and "alpha" are the same name.
        existing_team = Team.query.filter(db.func.lower(Team.name) == data["name"].lower(), Team.id != team.id).first()
        if existing_team:
            return jsonify({"error": "Team name already exists"}), 409

    # Update fields after validation passes
    changes = {}
    for field in ("name", "description", "status"):
        if field in data and data[field] != getattr(team, field):
            changes[field] = {"old": getattr(team, field), "new": data[field]}
            setattr(team, field, data[field])

    if changes:
        _audit(team, "updated", changes)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Team name already exists"}), 409
    return jsonify(team.to_dict()), 200
