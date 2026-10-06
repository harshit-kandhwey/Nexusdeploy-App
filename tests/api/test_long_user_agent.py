"""The User-Agent header is the client's to choose. audit_logs.user_agent is String(255): PostgreSQL refuses
a longer value, which made a login with a long header a 500 and lost the audit row of a failed attempt."""

from src.models.audit_log import AuditLog

LONG = "Mozilla/5.0 " + "x" * 400


def test_a_login_with_a_very_long_user_agent_succeeds_and_is_audited(app, client, auth_headers):
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "testuser", "password": "password123"},
        headers={"User-Agent": LONG},
    )

    assert r.status_code == 200
    with app.app_context():
        row = AuditLog.query.filter(AuditLog.user_agent.like("Mozilla/5.0 x%")).first()
        assert row is not None and len(row.user_agent) == 255 and row.user_agent == LONG[:255]


def test_a_failed_login_with_a_very_long_user_agent_is_still_a_401_with_its_audit_row(app, client, auth_headers):
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "testuser", "password": "wrong-password"},
        headers={"User-Agent": LONG},
    )

    assert r.status_code == 401
    with app.app_context():
        assert AuditLog.query.filter(AuditLog.user_agent == LONG[:255]).count() >= 1


def test_the_model_truncates_whatever_the_writer_passes():
    assert len(AuditLog(action="a", entity_type="e", entity_id=1, user_agent="y" * 1000).user_agent) == 255
    assert AuditLog(action="a", entity_type="e", entity_id=1, user_agent=None).user_agent is None
    assert AuditLog(action="a", entity_type="e", entity_id=1, user_agent="short").user_agent == "short"
