"""A token whose user row no longer exists is revoked. Every route that goes through the user lookup answers
401 anyway, but the revocation check is the one place all tokens pass, so it must not wave this one through."""

from flask_jwt_extended import create_access_token
from flask_jwt_extended.utils import decode_token

from src.extensions import db
from src.models.audit_log import AuditLog
from src.models.user import User


def _revoked(app, user_id, tv=0):
    manager = app.extensions["flask-jwt-extended"]
    with app.app_context():
        token = create_access_token(identity=str(user_id), additional_claims={"tv": tv})
        payload = decode_token(token)
        return manager._token_in_blocklist_callback({}, payload)


def test_a_token_for_a_user_that_does_not_exist_is_revoked(app):
    assert _revoked(app, 999999) is True


def test_a_token_for_an_existing_current_user_is_not_revoked(app, auth_headers):
    with app.app_context():
        user = User.query.filter_by(username="testuser").first()
        user_id, tv = user.id, user.token_version
    assert _revoked(app, user_id, tv) is False


def test_a_token_for_a_deleted_user_is_revoked(app, auth_headers):
    with app.app_context():
        user = User.query.filter_by(username="testuser").first()
        user_id, tv = user.id, user.token_version
        # The login that made auth_headers wrote an audit row; PostgreSQL enforces its foreign key to the user.
        AuditLog.query.filter_by(user_id=user_id).delete()
        db.session.delete(user)
        db.session.commit()
    assert _revoked(app, user_id, tv) is True
