import logging

import jwt as pyjwt
import pytest

from src import create_app
from src.config import ProductionConfig, secret_problems

GOOD_SECRET = "k3Jx9QvT2mZp7WcR5nHs8LdY4bFg6AeU"
GOOD_JWT = "Pq7Ve2Ns9Xa4Rm6Tb3Wz8Hd5Jc1Gy0Lf"


@pytest.fixture
def prod(monkeypatch, production_redis):
    """Set the production config's secrets; ProductionConfig reads env at import, so patch the class.

    JWT_RETIRED_SIGNING_KEYS is different: app.py reads it straight from os.environ at request
    time (not through the Config class), so it is set via monkeypatch.setenv, not setattr.
    """

    def _set(
        secret=GOOD_SECRET,
        jwt_secret=GOOD_JWT,
        db_uri="sqlite:///:memory:",
        jwt_key_id="primary",
        retired_signing_keys=None,
    ):
        monkeypatch.setattr(ProductionConfig, "SECRET_KEY", secret)
        monkeypatch.setattr(ProductionConfig, "JWT_SECRET_KEY", jwt_secret)
        monkeypatch.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", db_uri)
        monkeypatch.setattr(ProductionConfig, "JWT_SECRET_KEY_ID", jwt_key_id)
        monkeypatch.setattr(ProductionConfig, "EMAIL_BACKEND", "smtp")
        monkeypatch.setattr(ProductionConfig, "SMTP_USE_TLS", True)
        monkeypatch.setattr(ProductionConfig, "SCAN_BACKEND", "clamav")
        monkeypatch.setenv("METRICS_PORT", "9100")
        monkeypatch.setenv("METRICS_BIND", "127.0.0.1")
        if retired_signing_keys is None:
            monkeypatch.delenv("JWT_RETIRED_SIGNING_KEYS", raising=False)
        else:
            monkeypatch.setenv("JWT_RETIRED_SIGNING_KEYS", retired_signing_keys)

    return _set


def _startup_error():
    with pytest.raises(RuntimeError) as exc:
        create_app("production")
    return str(exc.value)


def test_distinct_random_secrets_start(prod):
    prod()
    assert create_app("production").config["JWT_SECRET_KEY"] == GOOD_JWT


@pytest.mark.parametrize(
    "placeholder",
    [
        "change-me-in-production",
        "dev-secret-key-DO-NOT-USE-IN-PROD-32b",
        "testing-secret-key-not-used-anywhere-else",
        "please-CHANGEME-" + "x" * 32,
    ],
)
def test_placeholder_secret_key_is_rejected(prod, placeholder):
    prod(secret=placeholder)
    message = _startup_error()
    assert "SECRET_KEY is a placeholder" in message


def test_placeholder_jwt_key_is_rejected(prod):
    prod(jwt_secret="change-me-in-production")
    assert "JWT_SECRET_KEY is a placeholder" in _startup_error()


def test_short_secret_is_rejected_at_the_boundary(prod):
    prod(secret=GOOD_SECRET[:31])
    assert "SECRET_KEY is shorter than 32" in _startup_error()
    prod(secret=GOOD_SECRET)
    create_app("production")


def test_jwt_key_must_differ_from_secret_key(prod):
    prod(jwt_secret=GOOD_SECRET)
    assert "JWT_SECRET_KEY must differ from SECRET_KEY" in _startup_error()


def test_jwt_key_has_no_secret_key_fallback(prod):
    prod(jwt_secret=None)
    message = _startup_error()
    assert "  - JWT_SECRET_KEY\n" in message + "\n"


def test_every_violation_is_reported_at_once(prod):
    prod(secret="change-me-in-production", jwt_secret="change-me-in-production", db_uri=None)
    message = _startup_error()
    for expected in (
        "SECRET_KEY is a placeholder",
        "SECRET_KEY is shorter than 32",
        "JWT_SECRET_KEY is a placeholder",
        "JWT_SECRET_KEY must differ from SECRET_KEY",
        "SQLALCHEMY_DATABASE_URI",
    ):
        assert expected in message


def test_secret_values_never_reach_the_error_or_the_log(prod, caplog):
    leaked = "change-me-LEAKCHECK"
    prod(secret=leaked, jwt_secret=leaked)
    with caplog.at_level(logging.CRITICAL):
        message = _startup_error()
    assert leaked not in message
    assert leaked not in caplog.text


def test_secret_problems_accepts_a_generated_key():
    assert secret_problems("SECRET_KEY", "9f3a1c7e5b2d8046a1c3e5f70b9d2468e1f3a5c7b9d0e2f4a6c8e0b1d3f5a7c9") == []


def test_jwt_algorithm_is_pinned(app):
    assert app.config["JWT_ALGORITHM"] == "HS256"
    assert app.config["JWT_DECODE_ALGORITHMS"] == ["HS256"]


def test_token_signed_with_another_algorithm_is_rejected(client, auth_headers, app):
    valid = auth_headers["Authorization"].split()[1]
    assert client.get("/api/v1/auth/me", headers=auth_headers).status_code == 200

    claims = pyjwt.decode(valid, options={"verify_signature": False})
    forged = pyjwt.encode(claims, app.config["JWT_SECRET_KEY"], algorithm="HS512")
    response = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {forged}"})

    assert response.status_code in (401, 422)


# ── JWT signing-key rotation ─────────────────────────────────────────────────


def test_issued_tokens_carry_the_current_kid_header(client, auth_headers, app):
    token = auth_headers["Authorization"].split()[1]
    header = pyjwt.get_unverified_header(token)
    assert header["kid"] == app.config["JWT_SECRET_KEY_ID"]


def test_jwt_signing_keys_defaults_to_just_the_current_key(app):
    assert app.config["JWT_SIGNING_KEYS"] == {app.config["JWT_SECRET_KEY_ID"]: app.config["JWT_SECRET_KEY"]}


def test_a_token_signed_with_a_retired_key_still_verifies(prod, monkeypatch):
    """The retired key authenticates a real user, and a key that was never configured does not."""
    from src.extensions import db
    from src.models.user import User

    prod(retired_signing_keys=f"old-key={GOOD_JWT[::-1]}")
    # The token blocklist needs a Redis that answers; the test one, not the unreachable address `prod` sets.
    monkeypatch.setattr(ProductionConfig, "REDIS_URL", "redis://localhost:6379/15")
    app = create_app("production")

    def token(secret, kid, user):
        return pyjwt.encode(
            {"sub": str(user.id), "type": "access", "fresh": False, "tv": user.token_version},
            secret,
            algorithm="HS256",
            headers={"kid": kid},
        )

    with app.app_context():
        db.create_all()
        try:
            user = User(email="rot@x.com", username="rotated", full_name="R")
            user.set_password("password123")
            db.session.add(user)
            db.session.commit()
            retired = token(GOOD_JWT[::-1], "old-key", user)
            unknown = token("never-configured-secret-value-123456", "never-configured", user)

            with app.test_client() as client:
                accepted = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {retired}"})
                refused = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {unknown}"})

            assert accepted.status_code == 200 and accepted.get_json()["username"] == "rotated"
            assert refused.status_code in (401, 422)
        finally:
            db.session.remove()
            db.drop_all()
            db.engine.dispose()


def test_a_forged_token_with_the_old_public_fallback_key_is_rejected(client, auth_headers):
    # Regression: an unknown kid used to fall back to the source-readable literal
    # "no-such-signing-key", so anyone could mint a token for any real user.
    valid = auth_headers["Authorization"].split()[1]
    assert client.get("/api/v1/auth/me", headers=auth_headers).status_code == 200

    claims = pyjwt.decode(valid, options={"verify_signature": False})
    forged = pyjwt.encode(claims, "no-such-signing-key", algorithm="HS256", headers={"kid": "never-configured"})
    response = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {forged}"})

    assert response.status_code in (401, 422)


def test_an_unrecognized_kid_is_rejected(app, client):
    forged = pyjwt.encode(
        {"sub": "1", "type": "access", "fresh": False, "tv": 0},
        "some-other-secret-entirely-unrelated-to-any-configured-key",
        algorithm="HS256",
        headers={"kid": "never-configured"},
    )
    response = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {forged}"})
    assert response.status_code in (401, 422)


def test_jwt_retired_signing_keys_malformed_pair_is_rejected(prod):
    prod(retired_signing_keys="not-a-kid-equals-secret-pair")
    assert "JWT_RETIRED_SIGNING_KEYS" in _startup_error()


def test_jwt_retired_signing_keys_duplicate_kid_is_rejected(prod):
    prod(retired_signing_keys=f"old={GOOD_JWT[::-1]},old={GOOD_SECRET[::-1]}")
    assert "entry #2 repeats the kid" in _startup_error()


def test_jwt_retired_signing_keys_same_kid_as_current_is_rejected(prod):
    prod(jwt_key_id="shared-kid", retired_signing_keys=f"shared-kid={GOOD_JWT[::-1]}")
    assert "entry #1 has the same kid as JWT_SECRET_KEY_ID" in _startup_error()


def test_jwt_retired_signing_keys_placeholder_secret_is_rejected(prod):
    prod(retired_signing_keys="old=change-me-in-production")
    assert "is a placeholder" in _startup_error()


def test_jwt_retired_signing_keys_short_secret_is_rejected(prod):
    prod(retired_signing_keys="old=" + "s" * 10)
    assert "is shorter than" in _startup_error()


def test_jwt_retired_signing_keys_accepts_a_valid_rotation(prod):
    prod(jwt_key_id="new-key", retired_signing_keys=f"old-key={GOOD_SECRET[::-1]}")
    app = create_app("production")
    assert app.config["JWT_SIGNING_KEYS"] == {"new-key": GOOD_JWT, "old-key": GOOD_SECRET[::-1]}


@pytest.mark.parametrize(
    "weak",
    [
        "a" * 32,
        "Kj3Xp9Qv2mZw" * 3 + "Kj3X",
        "0123456789abcdef" * 4,
        "a" * 32 + "1b2c3d4e",
        "Kj3Xp9Qv2mZw" * 3,
    ],
)
def test_a_low_variety_or_repeating_secret_is_rejected(weak):
    problems = secret_problems("SECRET_KEY", weak)
    assert len(problems) == 1 and problems[0].startswith("SECRET_KEY is too predictable")
    assert weak not in problems[0]


def test_twelve_distinct_characters_are_enough():
    assert secret_problems("SECRET_KEY", "abcdefghijkl" + "ab" * 10) == []
    assert secret_problems("SECRET_KEY", "abcdefghijk" + "ab" * 11) != []


def test_a_weak_secret_stops_production_startup(prod):
    prod(secret="a" * 40)
    assert "SECRET_KEY is too predictable" in _startup_error()
