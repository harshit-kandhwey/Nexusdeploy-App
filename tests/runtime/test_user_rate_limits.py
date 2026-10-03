"""
D14: authenticated requests are rate limited per user, anonymous ones per IP.
"""

import jwt as pyjwt
import pytest
from flask_jwt_extended import create_access_token, create_refresh_token

from src import create_app
from src.config import TestingConfig
from src.extensions import db, limiter
from src.models.team import Team
from src.models.user import User


@pytest.fixture
def limited(monkeypatch):
    """
    An app with rate limiting on and small budgets: 3 per hour per IP when anonymous,
    5 per hour per user when authenticated. Storage is in memory.
    """
    monkeypatch.setattr(TestingConfig, "RATELIMIT_ENABLED", True)
    monkeypatch.setattr(TestingConfig, "RATELIMIT_STORAGE_URI", "memory://")
    monkeypatch.setenv("RATELIMIT_DEFAULT", "3 per hour")
    monkeypatch.setenv("RATELIMIT_PER_USER", "5 per hour")
    app = create_app("testing")
    limiter.reset()  # the limiter is module-level: counters from an earlier test would carry over
    with app.app_context():
        db.create_all()
        team = Team(name="T")
        db.session.add(team)
        db.session.commit()
        for name in ("alice", "bob"):
            user = User(email=f"{name}@x.com", username=name, full_name=name, team_id=team.id)
            user.set_password("password123")
            db.session.add(user)
        db.session.commit()
        ids = {u.username: u.id for u in User.query.all()}
        tokens = {
            name: create_access_token(identity=str(uid), additional_claims={"tv": 0}) for name, uid in ids.items()
        }
        yield app, tokens, ids
        db.session.remove()
        db.drop_all()
        db.engine.dispose()


def _get(client, token=None, ip="10.0.0.1", path="/api/v1/teams"):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.get(path, headers=headers, environ_base={"REMOTE_ADDR": ip})


def _statuses(client, n, **kwargs):
    return [_get(client, **kwargs).status_code for _ in range(n)]


def test_anonymous_requests_are_limited_per_ip(limited):
    app, _, _ = limited
    client = app.test_client()

    assert _statuses(client, 4, ip="10.0.0.1") == [401, 401, 401, 429]
    assert _get(client, ip="10.0.0.2").status_code == 401  # another address has its own budget


def test_an_authenticated_user_has_their_own_larger_budget(limited):
    app, tokens, _ = limited
    client = app.test_client()

    assert _statuses(client, 6, token=tokens["alice"]) == [200] * 5 + [429]


def test_authenticated_requests_do_not_spend_the_ip_budget(limited):
    app, tokens, _ = limited
    client = app.test_client()
    _statuses(client, 5, token=tokens["alice"])

    assert _statuses(client, 3, ip="10.0.0.1") == [401, 401, 401]  # the anonymous budget is untouched


def test_two_users_behind_one_address_do_not_share_a_budget(limited):
    app, tokens, _ = limited
    client = app.test_client()

    assert _statuses(client, 6, token=tokens["alice"], ip="10.0.0.9")[-1] == 429
    assert _statuses(client, 5, token=tokens["bob"], ip="10.0.0.9") == [200] * 5


def test_one_user_from_two_addresses_shares_one_budget(limited):
    app, tokens, _ = limited
    client = app.test_client()

    first = _statuses(client, 3, token=tokens["alice"], ip="10.0.0.1")
    second = _statuses(client, 3, token=tokens["alice"], ip="10.0.0.2")

    assert first == [200, 200, 200] and second == [200, 200, 429]


@pytest.mark.parametrize("kind", ["garbage", "wrong_signature", "refresh_token", "expired"])
def test_a_token_that_is_not_a_valid_access_token_counts_as_anonymous(limited, kind):
    """Otherwise anyone could mint unlimited rate-limit keys, or skip the IP limit."""
    app, tokens, ids = limited
    client = app.test_client()
    with app.app_context():
        if kind == "garbage":
            token = "not-a-jwt"
        elif kind == "wrong_signature":
            token = pyjwt.encode(
                {"sub": str(ids["alice"]), "type": "access", "jti": "x", "fresh": False},
                "another-secret-key-of-32-bytes-or-more",
                "HS256",
            )
        elif kind == "refresh_token":
            token = create_refresh_token(identity=str(ids["alice"]))
        else:
            from datetime import timedelta

            token = create_access_token(identity=str(ids["alice"]), expires_delta=timedelta(seconds=-10))

    statuses = _statuses(client, 4, token=token)

    assert 429 not in statuses[:3] and statuses[3] == 429  # rejected as 401/422, then limited per IP


def test_operational_endpoints_stay_exempt(limited):
    app, tokens, _ = limited
    client = app.test_client()

    assert all(s != 429 for s in _statuses(client, 30, path="/live"))
    assert all(s != 429 for s in _statuses(client, 30, token=tokens["alice"], path="/live"))


def test_routes_with_their_own_limit_keep_it(monkeypatch):
    # Own app with a generous default: the fixture's 3/hour default would otherwise trip first and
    # make a 429 look like the register route's own limit when it is not.
    monkeypatch.setattr(TestingConfig, "RATELIMIT_ENABLED", True)
    monkeypatch.setattr(TestingConfig, "RATELIMIT_STORAGE_URI", "memory://")
    monkeypatch.setenv("RATELIMIT_DEFAULT", "1000 per hour")
    app = create_app("testing")
    limiter.reset()
    with app.app_context():
        db.create_all()
    client = app.test_client()

    codes = [
        client.post(
            "/api/v1/auth/register",
            json={"email": f"n{i}@x.com", "username": f"newbie{i}", "password": "password123"},
        ).status_code
        for i in range(6)
    ]

    # register is 5 per hour per IP: the first five pass, the sixth is the route's own 429.
    assert 429 not in codes[:5]
    assert codes[5] == 429


def test_the_defaults_when_nothing_is_configured():
    app = create_app("testing")

    assert app.config["RATELIMIT_DEFAULT"] == "200 per day;50 per hour"
    assert app.config["RATELIMIT_PER_USER"] == "1000 per hour"


@pytest.mark.parametrize("var", ["RATELIMIT_DEFAULT", "RATELIMIT_PER_USER"])
@pytest.mark.parametrize("bad", ["lots", "10 per fortnight", "per hour", "0 per hour x"])
def test_an_invalid_limit_stops_startup_naming_the_variable(monkeypatch, var, bad):
    monkeypatch.setenv(var, bad)

    with pytest.raises(RuntimeError, match=var):
        create_app("testing")


def test_both_invalid_limits_are_reported_at_once(monkeypatch):
    monkeypatch.setenv("RATELIMIT_DEFAULT", "lots")
    monkeypatch.setenv("RATELIMIT_PER_USER", "many")

    with pytest.raises(RuntimeError) as exc:
        create_app("testing")

    assert "RATELIMIT_DEFAULT" in str(exc.value) and "RATELIMIT_PER_USER" in str(exc.value)


def test_several_limits_can_be_combined(monkeypatch):
    monkeypatch.setenv("RATELIMIT_PER_USER", "100 per minute;2000 per hour")

    assert create_app("testing").config["RATELIMIT_PER_USER"] == "100 per minute;2000 per hour"
