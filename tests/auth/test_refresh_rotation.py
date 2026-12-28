"""
D14: refresh tokens are single use. Using one issues its replacement; presenting a consumed one again
(after a short grace for retries) revokes every token from that login.
"""

import threading

import jwt as pyjwt
import pytest
from flask_jwt_extended import create_refresh_token

from src import extensions
from src.config import TestingConfig, parse_security_options
from src.models.audit_log import AuditLog
from src.services import sessions


@pytest.fixture
def no_grace(monkeypatch):
    """Any replay counts as reuse at once (request this fixture before `client`)."""
    monkeypatch.setenv("REFRESH_REUSE_GRACE_SECONDS", "0")


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _login(client):
    r = client.post("/api/v1/auth/login", json={"username": "testuser", "password": "password123"})
    assert r.status_code == 200
    return r.json["access_token"], r.json["refresh_token"]


def _refresh(client, refresh_token):
    return client.post("/api/v1/auth/refresh", headers=_bearer(refresh_token))


def _claims(token):
    return pyjwt.decode(token, options={"verify_signature": False})


def _me(client, access_token):
    return client.get("/api/v1/auth/me", headers=_bearer(access_token)).status_code


# ── rotation ─────────────────────────────────────────────────────────────────


def test_a_refresh_returns_a_new_access_token_and_a_new_refresh_token(client, auth_headers):
    access, refresh = _login(client)

    r = _refresh(client, refresh)

    assert r.status_code == 200
    assert r.json["access_token"] and r.json["refresh_token"]
    assert r.json["refresh_token"] != refresh
    assert _me(client, r.json["access_token"]) == 200


def test_the_replacement_stays_in_the_same_family(client, auth_headers):
    _, refresh = _login(client)

    new = _refresh(client, refresh).json

    assert _claims(refresh)["fid"] == _claims(new["refresh_token"])["fid"] == _claims(new["access_token"])["fid"]


def test_every_login_starts_its_own_family(client, auth_headers):
    (_, first), (_, second) = _login(client), _login(client)

    assert _claims(first)["fid"] != _claims(second)["fid"]


def test_the_chain_can_be_followed_indefinitely(client, auth_headers):
    _, refresh = _login(client)
    for _ in range(5):
        r = _refresh(client, refresh)
        assert r.status_code == 200
        refresh = r.json["refresh_token"]


# ── reuse ────────────────────────────────────────────────────────────────────


def test_replaying_a_consumed_token_revokes_the_whole_family(no_grace, client, auth_headers):
    _, stolen = _login(client)
    rotated = _refresh(client, stolen).json  # the user rotates it

    replay = _refresh(client, stolen)  # the thief replays the old one

    assert replay.status_code == 401
    assert _refresh(client, rotated["refresh_token"]).status_code == 401
    assert _me(client, rotated["access_token"]) == 401


def test_the_other_way_round_is_the_same(no_grace, client, auth_headers):
    """The thief rotates first; the user's next refresh is the replay, and ends the thief's session too."""
    _, shared = _login(client)
    thief = _refresh(client, shared).json

    assert _refresh(client, shared).status_code == 401
    assert _refresh(client, thief["refresh_token"]).status_code == 401
    assert _me(client, thief["access_token"]) == 401


def test_the_replay_response_looks_like_any_revoked_token(no_grace, client, auth_headers):
    _, refresh = _login(client)
    _refresh(client, refresh)

    r = _refresh(client, refresh)

    assert r.status_code == 401 and r.json == {"msg": "Token has been revoked", "error": "Token has been revoked"}


def test_another_login_of_the_same_user_is_not_touched(no_grace, client, auth_headers):
    (_, refresh_a), (access_b, refresh_b) = _login(client), _login(client)
    _refresh(client, refresh_a)
    _refresh(client, refresh_a)  # replay in family A

    assert _refresh(client, refresh_b).status_code == 200
    assert _me(client, access_b) == 200


def test_a_replay_is_audited_once(no_grace, app, client, auth_headers):
    _, refresh = _login(client)
    _refresh(client, refresh)
    _refresh(client, refresh)
    _refresh(client, refresh)

    with app.app_context():
        assert AuditLog.query.filter_by(action="refresh_token_reuse").count() == 1


def test_a_replay_inside_the_grace_window_is_refused_but_does_not_end_the_session(client, auth_headers):
    """A retry after a lost response must not sign the user out (default grace: 10 s)."""
    _, refresh = _login(client)
    rotated = _refresh(client, refresh).json

    retry = _refresh(client, refresh)

    assert retry.status_code == 401
    assert _refresh(client, rotated["refresh_token"]).status_code == 200


# ── concurrency ──────────────────────────────────────────────────────────────


@pytest.fixture
def connection_per_thread(monkeypatch, tmp_path):
    """
    In-memory SQLite is a single connection that every thread shares, so two requests at once corrupt each
    other's queries (IndexError, InterfaceError, a spurious 401 or 403). A throwaway file gives each request its
    own connection, as a server database does. Request this fixture before `app`.
    """
    if TestingConfig.SQLALCHEMY_DATABASE_URI != "sqlite:///:memory:":
        return
    monkeypatch.setattr(TestingConfig, "SQLALCHEMY_DATABASE_URI", f"sqlite:///{tmp_path / 'race.db'}")
    # The testing config refuses any SQLite file, to protect the development one; this file is the test's own.
    monkeypatch.setattr("src.app.is_disposable_test_database", lambda uri: True)


def _race(app, refresh_token):
    """Two refreshes with one token, both past the revocation check before either consumes it."""
    results = []
    meet = threading.Barrier(2)
    claim = sessions.claim_refresh

    def claim_together(payload, fid):
        meet.wait(timeout=10)
        return claim(payload, fid)

    def go():
        results.append(_refresh(app.test_client(), refresh_token))

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(sessions, "claim_refresh", claim_together)
        workers = [threading.Thread(target=go) for _ in range(2)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(timeout=30)
    return results


def test_two_simultaneous_refreshes_with_one_token_have_exactly_one_winner(
    connection_per_thread, app, client, auth_headers
):
    _, refresh = _login(client)

    results = _race(app, refresh)

    assert sorted(r.status_code for r in results) == [200, 401]
    winner = next(r for r in results if r.status_code == 200)
    assert _refresh(client, winner.json["refresh_token"]).status_code == 200  # the loser did not end the session


def test_a_simultaneous_replay_after_the_grace_ends_the_session(
    no_grace, connection_per_thread, app, client, auth_headers
):
    _, refresh = _login(client)

    results = _race(app, refresh)

    assert sorted(r.status_code for r in results) == [200, 401]
    winner = next(r for r in results if r.status_code == 200)
    assert _refresh(client, winner.json["refresh_token"]).status_code == 401


# ── tokens from before rotation existed ──────────────────────────────────────


def test_a_token_without_a_family_is_accepted_and_starts_one(no_grace, app, client, auth_headers):
    with app.app_context():
        uid = client.get("/api/v1/auth/me", headers=auth_headers).json["id"]
        legacy = create_refresh_token(identity=str(uid), additional_claims={"tv": 0})
    assert "fid" not in _claims(legacy)

    new = _refresh(client, legacy)

    assert new.status_code == 200 and _claims(new.json["refresh_token"])["fid"]
    # a replay of the old token ends the family it started
    assert _refresh(client, legacy).status_code == 401
    assert _refresh(client, new.json["refresh_token"]).status_code == 401


# ── logout ───────────────────────────────────────────────────────────────────


def test_logout_ends_the_family_even_if_the_client_does_not_send_its_refresh_token(client, auth_headers):
    access, refresh = _login(client)

    assert client.post("/api/v1/auth/logout", headers=_bearer(access)).status_code == 200

    assert _refresh(client, refresh).status_code == 401


def test_logout_leaves_other_logins_alone(client, auth_headers):
    (access_a, _), (_, refresh_b) = _login(client), _login(client)

    client.post("/api/v1/auth/logout", headers=_bearer(access_a))

    assert _refresh(client, refresh_b).status_code == 200


# ── state and settings ───────────────────────────────────────────────────────


def test_a_consumed_token_is_also_on_the_blocklist(client, auth_headers):
    """So a replay is stopped before the view runs, as any revoked token is."""
    _, refresh = _login(client)
    _refresh(client, refresh)

    assert extensions.redis_client.exists(f"jti_blocklist:{_claims(refresh)['jti']}")


def test_the_consumed_marker_expires_with_the_token(client, auth_headers):
    _, refresh = _login(client)
    _refresh(client, refresh)

    ttl = extensions.redis_client.ttl(f"refresh_used:{_claims(refresh)['jti']}")

    assert 0 < ttl <= 30 * 24 * 3600


def test_grace_setting_defaults_and_bounds():
    assert parse_security_options({})[0]["refresh_reuse_grace"] == 10
    assert parse_security_options({"REFRESH_REUSE_GRACE_SECONDS": "0"})[1] == []
    assert parse_security_options({"REFRESH_REUSE_GRACE_SECONDS": "300"})[1] == []
    for bad in ("-1", "301", "soon"):
        assert any(
            "REFRESH_REUSE_GRACE_SECONDS" in e for e in parse_security_options({"REFRESH_REUSE_GRACE_SECONDS": bad})[1]
        )
