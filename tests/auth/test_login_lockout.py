"""
D14: repeated failed logins lock the username, with a lock that doubles on every further failure up
to a cap. A locked name is refused before the password is checked, the same for real and unknown names.
"""

from unittest.mock import patch

import pytest

from src import extensions
from src.config import parse_security_options
from src.models.audit_log import AuditLog

NAMES = ("testuser", "nobody", "ghost", "other")
GOOD = {"username": "testuser", "password": "password123"}
LOCAL = "127.0.0.1"  # the test client's address
OTHER_ADDRESSES = [f"203.0.113.{n}" for n in range(1, 31)]


def _wipe():
    for name in NAMES:
        extensions.redis_client.delete(f"login_fail:{name}", f"login_lock:{name}")
        for address in [LOCAL, *OTHER_ADDRESSES]:
            extensions.redis_client.delete(f"login_fail_ip:{address}:{name}", f"login_lock_ip:{address}:{name}")


@pytest.fixture
def lockout_on(monkeypatch):
    """Threshold 5, base 60 s, max 900 s (request this fixture before `client`)."""
    monkeypatch.setenv("LOGIN_LOCKOUT_THRESHOLD", "5")
    monkeypatch.delenv("LOGIN_LOCKOUT_BASE_SECONDS", raising=False)
    monkeypatch.delenv("LOGIN_LOCKOUT_MAX_SECONDS", raising=False)
    from src.app import create_app

    create_app("testing")  # makes sure the Redis client exists for the cleanup below
    _wipe()
    yield
    _wipe()


def _fail(client, username="testuser", password="wrong-password"):
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


def _lock_ttl(username="testuser"):
    """The per-address lock of the test client's own address."""
    return extensions.redis_client.ttl(f"login_lock_ip:{LOCAL}:{username}")


# ── the lock ─────────────────────────────────────────────────────────────────


def test_five_failures_lock_the_username_and_a_correct_password_is_then_refused(lockout_on, client, auth_headers):
    for _ in range(5):
        assert _fail(client).status_code == 401

    r = client.post("/api/v1/auth/login", json=GOOD)

    assert r.status_code == 429
    assert r.json["error"].startswith("Too many failed login attempts")
    assert 0 < r.json["retry_after"] <= 60
    assert r.headers["Retry-After"] == str(r.json["retry_after"])


def test_four_failures_do_not_lock(lockout_on, client, auth_headers):
    for _ in range(4):
        _fail(client)

    assert client.post("/api/v1/auth/login", json=GOOD).status_code == 200


def test_the_lock_is_per_username(lockout_on, client, auth_headers):
    for _ in range(5):
        _fail(client)

    assert _fail(client, "other").status_code == 401


def test_case_and_spacing_share_one_counter(lockout_on, client, auth_headers):
    for name in ("testuser", "TESTUSER", "TestUser", " testuser ", "testuser"):
        _fail(client, name)

    assert client.post("/api/v1/auth/login", json=GOOD).status_code == 429


def test_an_unknown_username_locks_exactly_like_a_real_one(lockout_on, client, auth_headers):
    """Otherwise the lockout would tell an attacker which usernames exist."""
    for _ in range(5):
        _fail(client, "testuser")
        _fail(client, "nobody")

    real = client.post("/api/v1/auth/login", json=GOOD)
    unknown = client.post("/api/v1/auth/login", json={"username": "nobody", "password": "password123"})

    assert real.status_code == unknown.status_code == 429
    assert real.json.keys() == unknown.json.keys()
    assert set(real.headers.keys()) == set(unknown.headers.keys())


def test_attempts_during_a_lock_do_not_extend_it(lockout_on, client, auth_headers):
    for _ in range(5):
        _fail(client)
    before = _lock_ttl()

    for _ in range(10):
        assert _fail(client).status_code == 429

    assert _lock_ttl() <= before


def test_a_success_clears_the_count(lockout_on, client, auth_headers):
    for _ in range(4):
        _fail(client)
    assert client.post("/api/v1/auth/login", json=GOOD).status_code == 200

    for _ in range(4):
        assert _fail(client).status_code == 401

    assert client.post("/api/v1/auth/login", json=GOOD).status_code == 200


# ── backoff ──────────────────────────────────────────────────────────────────


def _expire_the_lock(username="testuser"):
    extensions.redis_client.delete(f"login_lock_ip:{LOCAL}:{username}", f"login_lock:{username}")


def test_each_further_failure_doubles_the_lock_up_to_the_cap(lockout_on, client, auth_headers):
    seen = []
    for _ in range(5):
        _fail(client)
    seen.append(_lock_ttl())
    for _ in range(6):
        _expire_the_lock()
        _fail(client)
        seen.append(_lock_ttl())

    # 60, 120, 240, 480, 900 (capped), 900 ...; ttl is a whole second below the duration
    expected = [60, 120, 240, 480, 900, 900, 900]
    assert all(e - 2 <= got <= e for got, e in zip(seen, expected)), seen


def test_the_lock_is_left_when_it_expires_and_a_correct_password_works(lockout_on, client, auth_headers):
    for _ in range(5):
        _fail(client)
    _expire_the_lock()

    assert client.post("/api/v1/auth/login", json=GOOD).status_code == 200
    assert extensions.redis_client.get("login_fail:testuser") is None


def test_the_counter_forgets_after_the_max_lock_time_of_quiet(lockout_on, client, auth_headers):
    _fail(client)

    assert 0 < extensions.redis_client.ttl("login_fail:testuser") <= 900


# ── settings ─────────────────────────────────────────────────────────────────


def test_the_thresholds_are_configurable(monkeypatch, client, auth_headers):
    monkeypatch.setenv("LOGIN_LOCKOUT_THRESHOLD", "2")
    monkeypatch.setenv("LOGIN_LOCKOUT_BASE_SECONDS", "30")
    from src.app import create_app

    app = create_app("testing")
    _wipe()
    try:
        assert (app.config["LOGIN_LOCKOUT_THRESHOLD"], app.config["LOGIN_LOCKOUT_BASE_SECONDS"]) == (2, 30)
    finally:
        _wipe()


def test_a_threshold_of_zero_turns_it_off(client, auth_headers):
    for _ in range(12):
        assert _fail(client).status_code == 401

    assert client.post("/api/v1/auth/login", json=GOOD).status_code == 200


def test_defaults_and_validation():
    options, errors = parse_security_options({})
    assert (options["lockout_threshold"], options["lockout_base"], options["lockout_max"]) == (
        5,
        60,
        900,
    ) and not errors
    assert parse_security_options({}, lockout_default=0)[0]["lockout_threshold"] == 0

    for env in (
        {"LOGIN_LOCKOUT_THRESHOLD": "-1"},
        {"LOGIN_LOCKOUT_THRESHOLD": "101"},
        {"LOGIN_LOCKOUT_THRESHOLD": "x"},
        {"LOGIN_LOCKOUT_BASE_SECONDS": "0"},
        {"LOGIN_LOCKOUT_MAX_SECONDS": "0"},
        {"LOGIN_LOCKOUT_BASE_SECONDS": "600", "LOGIN_LOCKOUT_MAX_SECONDS": "300"},
    ):
        assert parse_security_options(env)[1], env


# ── audit and resilience ─────────────────────────────────────────────────────


def test_locking_is_audited_once_with_the_duration(lockout_on, app, client, auth_headers):
    for _ in range(5):
        _fail(client)
    _fail(client)  # refused while locked: not another lock

    with app.app_context():
        rows = AuditLog.query.filter_by(action="login_locked").all()
        assert len(rows) == 1 and rows[0].changes["locked_seconds"] == 60
        assert "wrong-password" not in str(rows[0].changes)


def test_a_redis_failure_does_not_block_logins(lockout_on, client, auth_headers):
    """Lockout is an extra defence; the password check still decides."""
    with patch("src.services.lockout._redis") as broken:
        broken.side_effect = ConnectionError("redis down")
        good = client.post("/api/v1/auth/login", json=GOOD)
        bad = _fail(client)

    assert good.status_code == 200
    assert bad.status_code == 401


# ── per address and username ───────────────────────────────────────────────


def _from(client, address, password="wrong-password", username="testuser"):
    return client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
        environ_base={"REMOTE_ADDR": address},
    )


def test_an_attacker_cannot_lock_the_owner_out_from_another_address(lockout_on, client, auth_headers):
    for _ in range(5):
        assert _from(client, "203.0.113.1").status_code == 401
    assert _from(client, "203.0.113.1", "password123").status_code == 429  # the attacker's own address is locked

    owner = _from(client, "203.0.113.2", "password123")

    assert owner.status_code == 200


def test_failures_from_one_address_do_not_set_the_name_wide_lock(lockout_on, client, auth_headers):
    for _ in range(5):
        _from(client, "203.0.113.1")

    assert extensions.redis_client.exists("login_lock:testuser") == 0
    assert extensions.redis_client.exists("login_lock_ip:203.0.113.1:testuser") == 1


def test_many_addresses_together_still_lock_the_name_for_everyone(lockout_on, client, auth_headers):
    """A guesser spreading attempts thin (4 each, below the per-address lock) hits the name-wide limit."""
    for address in OTHER_ADDRESSES[:25]:
        assert _from(client, address).status_code == 401
        assert extensions.redis_client.exists(f"login_lock_ip:{address}:testuser") == 0

    assert _from(client, "203.0.113.30", "password123").status_code == 429


def test_a_success_clears_the_callers_pair_and_the_name(lockout_on, client, auth_headers):
    for _ in range(4):
        _from(client, "203.0.113.3")
    assert _from(client, "203.0.113.3", "password123").status_code == 200

    assert extensions.redis_client.exists("login_fail_ip:203.0.113.3:testuser") == 0
    assert extensions.redis_client.exists("login_fail:testuser") == 0


def test_the_name_wide_threshold_is_configurable_and_zero_turns_it_off():
    options, errors = parse_security_options({})
    assert options["lockout_name_threshold"] == 25 and not errors
    assert parse_security_options({"LOGIN_LOCKOUT_NAME_THRESHOLD": "0"})[0]["lockout_name_threshold"] == 0
    for bad in ("-1", "1001", "x"):
        assert parse_security_options({"LOGIN_LOCKOUT_NAME_THRESHOLD": bad})[1], bad


def test_lockout_off_also_turns_the_name_wide_lock_off(client, auth_headers):
    assert client.application.config["LOGIN_LOCKOUT_NAME_THRESHOLD"] == 0  # the test config has lockout off
