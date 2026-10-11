"""
D11: a login for a username that does not exist costs the same as one for a real user with the
wrong password, so response time does not reveal which usernames exist.
"""

import statistics
import time
from unittest.mock import patch

import bcrypt
import pytest

from src import create_app
from src.extensions import db
from src.models.team import Team
from src.models.user import User


def _register(client):
    return client.post(
        "/api/v1/auth/register", json={"email": "real@x.com", "username": "realuser", "password": "correct-horse-1"}
    )


def _login(client, username, password):
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


def test_an_unknown_username_still_runs_a_bcrypt_check(client):
    with patch("src.models.user.bcrypt.checkpw", wraps=bcrypt.checkpw) as checkpw:
        r = _login(client, "nobody", "whatever-password")

    assert r.status_code == 401
    assert checkpw.call_count == 1


def test_a_known_username_with_a_wrong_password_runs_one_check_too(client):
    _register(client)

    with patch("src.models.user.bcrypt.checkpw", wraps=bcrypt.checkpw) as checkpw:
        r = _login(client, "realuser", "wrong-password")

    assert r.status_code == 401
    assert checkpw.call_count == 1


def test_the_dummy_check_uses_the_configured_cost(monkeypatch):
    from src.models import user as user_module

    monkeypatch.setattr(user_module, "_DUMMY_HASHES", {})
    monkeypatch.setenv("BCRYPT_ROUNDS", "6")
    app = create_app("testing")

    with app.app_context():
        assert User.dummy_hash().split(b"$")[2] == b"06"


def test_the_dummy_hash_is_made_at_startup(monkeypatch):
    from src.models import user as user_module

    monkeypatch.setattr(user_module, "_DUMMY_HASHES", {})
    monkeypatch.setenv("BCRYPT_ROUNDS", "5")

    create_app("testing")

    assert 5 in user_module._DUMMY_HASHES


def test_the_dummy_check_never_authenticates(client):
    assert _login(client, "nobody", "").status_code in (400, 401)
    assert _login(client, "nobody", "x" * 100).status_code == 401


def test_an_over_long_password_is_alike_for_known_and_unknown_users(client):
    _register(client)

    with patch("src.models.user.bcrypt.checkpw", wraps=bcrypt.checkpw) as checkpw:
        assert _login(client, "realuser", "p" * 100).status_code == 401
        assert _login(client, "nobody", "p" * 100).status_code == 401

    assert checkpw.call_count == 0


def test_the_response_body_is_identical_for_known_and_unknown(client):
    _register(client)

    known = _login(client, "realuser", "wrong-password")
    unknown = _login(client, "nobody", "wrong-password")

    assert known.status_code == unknown.status_code == 401
    assert known.json == unknown.json


def _median_seconds(fn, runs=5):
    samples = []
    for _ in range(runs):
        start = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - start)
    return statistics.median(samples)


def test_unknown_and_known_usernames_take_comparable_time(monkeypatch):
    """A real measurement at a cost high enough that one bcrypt round dominates (about 60 ms)."""
    monkeypatch.setenv("BCRYPT_ROUNDS", "10")
    app = create_app("testing")
    with app.app_context():
        db.create_all()
        db.session.add(Team(name="T"))
        db.session.commit()
    client = app.test_client()
    try:
        _register(client)

        known = _median_seconds(lambda: _login(client, "realuser", "wrong-password"))
        unknown = _median_seconds(lambda: _login(client, "nobody", "wrong-password"))

        assert known > 0.02, "the known-user path should include a real bcrypt round"
        assert unknown == pytest.approx(known, rel=0.5), f"known {known:.3f}s vs unknown {unknown:.3f}s"
    finally:
        with app.app_context():
            db.drop_all()
            db.engine.dispose()
