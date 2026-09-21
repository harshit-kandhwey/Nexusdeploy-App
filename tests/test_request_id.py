import logging

import pytest

from src.extensions import db
from src.models.audit_log import AuditLog
from src.models.team import Team
from src.models.user import User
from src.request_id import LOG_FORMAT

HEADER = "X-Request-ID"


def test_an_id_is_generated_and_returned(client):
    first = client.get("/live").headers[HEADER]
    second = client.get("/live").headers[HEADER]

    assert len(first) == 32 and first != second


def test_a_valid_incoming_id_is_kept(client):
    assert client.get("/live", headers={HEADER: "trace-1.a_B"}).headers[HEADER] == "trace-1.a_B"


@pytest.mark.parametrize("bad", ["x" * 65, "has space", "semi;colon", "<script>", "éè"])
def test_an_unsafe_incoming_id_is_replaced(client, bad):
    got = client.get("/live", headers={HEADER: bad.encode("utf-8").decode("latin-1")}).headers[HEADER]

    assert got != bad and len(got) == 32


def test_the_id_is_on_error_responses_too(client):
    response = client.get("/api/v1/doesnotexist", headers={HEADER: "err-1"})

    assert response.status_code == 404
    assert response.headers[HEADER] == "err-1"


def test_log_records_carry_the_request_id(app, client, caplog):
    # A logger created here: migrations/env.py runs logging.config.fileConfig, which
    # disables every logger that already exists (including app.logger) for the rest
    # of the process, whichever test ran the migration first.
    logger = logging.getLogger(f"test.request_id.{id(app)}")

    @app.route("/_log")
    def log_route():
        logger.warning("inside request")
        return "ok"

    with caplog.at_level(logging.WARNING):
        client.get("/_log", headers={HEADER: "log-1"})
        logger.warning("outside request")

    inside = next(r for r in caplog.records if r.getMessage() == "inside request")
    outside = next(r for r in caplog.records if r.getMessage() == "outside request")
    assert inside.request_id == "log-1"
    assert outside.request_id == "-"


def test_log_format_includes_the_request_id():
    assert "%(request_id)s" in LOG_FORMAT


def _make_user(app):
    with app.app_context():
        team = Team(name="T")
        db.session.add(team)
        db.session.commit()
        user = User(email="a@x.com", username="alice", full_name="A", team_id=team.id)
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()


def _login(client, **kwargs):
    return client.post("/api/v1/auth/login", json={"username": "alice", "password": "password123"}, **kwargs)


def test_audit_row_stores_the_supplied_request_id(app, client):
    _make_user(app)

    assert _login(client, headers={HEADER: "audit-1"}).status_code == 200

    with app.app_context():
        assert AuditLog.query.filter_by(action="login").one().request_id == "audit-1"


def test_audit_row_stores_the_generated_request_id(app, client):
    _make_user(app)

    response = _login(client)

    with app.app_context():
        assert AuditLog.query.filter_by(action="login").one().request_id == response.headers[HEADER]


def test_audit_row_outside_a_request_has_no_request_id(app):
    with app.app_context():
        row = AuditLog(action="created", entity_type="task", entity_id=1)
        db.session.add(row)
        db.session.commit()

        assert row.request_id is None
