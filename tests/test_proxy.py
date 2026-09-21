import pytest
from conftest import reset_schema
from flask import request
from flask_limiter.util import get_remote_address

from src import create_app
from src.config import parse_trusted_proxy_count
from src.extensions import db
from src.models.audit_log import AuditLog
from src.models.team import Team
from src.models.user import User


@pytest.fixture
def make_app(monkeypatch):
    """Build the app with TRUSTED_PROXY_COUNT set; each app gets a clean schema."""
    built = []

    def _make(count=None):
        if count is None:
            monkeypatch.delenv("TRUSTED_PROXY_COUNT", raising=False)
        else:
            monkeypatch.setenv("TRUSTED_PROXY_COUNT", str(count))
        app = create_app("testing")

        @app.route("/_who")
        def who():
            return {"remote_addr": request.remote_addr, "limiter_key": get_remote_address(), "scheme": request.scheme}

        ctx = app.app_context()
        ctx.push()
        reset_schema()
        db.create_all()
        built.append(ctx)
        return app

    yield _make
    for ctx in built:
        reset_schema()
        db.engine.dispose()
        ctx.pop()


def _who(app, **headers):
    return app.test_client().get("/_who", headers=headers, environ_base={"REMOTE_ADDR": "10.0.0.1"}).json


def test_forwarded_headers_are_ignored_by_default(make_app):
    body = _who(make_app(), **{"X-Forwarded-For": "6.6.6.6", "X-Forwarded-Proto": "https"})

    assert body == {"remote_addr": "10.0.0.1", "limiter_key": "10.0.0.1", "scheme": "http"}


def test_zero_is_the_same_as_unset(make_app):
    assert _who(make_app(0), **{"X-Forwarded-For": "6.6.6.6"})["remote_addr"] == "10.0.0.1"


def test_one_trusted_proxy_uses_the_forwarded_client(make_app):
    body = _who(make_app(1), **{"X-Forwarded-For": "9.9.9.9", "X-Forwarded-Proto": "https"})

    assert body == {"remote_addr": "9.9.9.9", "limiter_key": "9.9.9.9", "scheme": "https"}


def test_client_supplied_prefix_is_not_trusted_with_one_hop(make_app):
    """The client sent '6.6.6.6'; the trusted proxy appended the real peer."""
    assert _who(make_app(1), **{"X-Forwarded-For": "6.6.6.6, 9.9.9.9"})["remote_addr"] == "9.9.9.9"


def test_two_trusted_proxies_skip_two_hops_from_the_right(make_app):
    assert _who(make_app(2), **{"X-Forwarded-For": "6.6.6.6, 9.9.9.9, 10.9.9.9"})["remote_addr"] == "9.9.9.9"


def test_trusted_proxy_without_the_header_keeps_the_peer_address(make_app):
    assert _who(make_app(1))["remote_addr"] == "10.0.0.1"


def test_audit_row_records_the_forwarded_client(make_app):
    app = make_app(1)
    team = Team(name="T")
    db.session.add(team)
    db.session.commit()
    user = User(email="a@x.com", username="alice", full_name="A", team_id=team.id)
    user.set_password("password123")
    db.session.add(user)
    db.session.commit()

    response = app.test_client().post(
        "/api/v1/auth/login",
        json={"username": "alice", "password": "password123"},
        headers={"X-Forwarded-For": "6.6.6.6, 9.9.9.9"},
        environ_base={"REMOTE_ADDR": "10.0.0.1"},
    )

    assert response.status_code == 200
    assert AuditLog.query.filter_by(action="login").one().ip_address == "9.9.9.9"


@pytest.mark.parametrize("raw", ["abc", "-1", "1.5", "1 2", "0x1"])
def test_invalid_count_fails_startup_naming_the_variable(monkeypatch, raw):
    monkeypatch.setenv("TRUSTED_PROXY_COUNT", raw)

    with pytest.raises(RuntimeError, match="TRUSTED_PROXY_COUNT"):
        create_app("testing")


@pytest.mark.parametrize("raw,expected", [(None, 0), ("", 0), ("  ", 0), ("0", 0), (" 2 ", 2), ("10", 10)])
def test_parse_trusted_proxy_count(raw, expected):
    assert parse_trusted_proxy_count(raw) == expected
