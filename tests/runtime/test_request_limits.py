from datetime import timedelta

import jwt as pyjwt
import pytest

from src import create_app
from src.config import ProductionConfig, TestingConfig, parse_security_options
from src.extensions import db
from src.models.team import Team
from src.models.user import User

VARS = (
    "MAX_CONTENT_LENGTH",
    "BCRYPT_ROUNDS",
    "JWT_ACCESS_TOKEN_EXPIRES_SECONDS",
    "JWT_REFRESH_TOKEN_EXPIRES_SECONDS",
    "CORS_ORIGINS",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in VARS:
        monkeypatch.delenv(name, raising=False)


# ── parsing ──────────────────────────────────────────────────────────────────


def test_defaults():
    options, errors = parse_security_options({})

    assert errors == []
    assert options == {
        "MAX_CONTENT_LENGTH": 1024 * 1024,
        "BCRYPT_ROUNDS": 12,
        "access_seconds": 3600,
        "refresh_seconds": 30 * 24 * 3600,
        "refresh_reuse_grace": 10,
        "lockout_threshold": 5,
        "lockout_name_threshold": 25,
        "lockout_base": 60,
        "lockout_max": 900,
    }


def test_overrides():
    env = {
        "MAX_CONTENT_LENGTH": "5000000",
        "BCRYPT_ROUNDS": "14",
        "JWT_ACCESS_TOKEN_EXPIRES_SECONDS": "900",
        "JWT_REFRESH_TOKEN_EXPIRES_SECONDS": "86400",
    }

    options, errors = parse_security_options(env)

    assert errors == []
    assert options["MAX_CONTENT_LENGTH"] == 5000000 and options["BCRYPT_ROUNDS"] == 14
    assert options["access_seconds"] == 900 and options["refresh_seconds"] == 86400


@pytest.mark.parametrize(
    "env,fragment",
    [
        ({"MAX_CONTENT_LENGTH": "big"}, "MAX_CONTENT_LENGTH must be an integer"),
        ({"MAX_CONTENT_LENGTH": "100"}, "MAX_CONTENT_LENGTH must be at least 1024"),
        ({"BCRYPT_ROUNDS": "3"}, "BCRYPT_ROUNDS must be between 4 and 20"),
        ({"BCRYPT_ROUNDS": "21"}, "BCRYPT_ROUNDS must be between 4 and 20"),
        ({"JWT_ACCESS_TOKEN_EXPIRES_SECONDS": "5"}, "JWT_ACCESS_TOKEN_EXPIRES_SECONDS must be at least 60"),
        (
            {"JWT_ACCESS_TOKEN_EXPIRES_SECONDS": "7200", "JWT_REFRESH_TOKEN_EXPIRES_SECONDS": "3600"},
            "REFRESH_TOKEN_EXPIRES_SECONDS must not be shorter",
        ),
    ],
)
def test_invalid_values_are_reported(env, fragment):
    _, errors = parse_security_options(env)

    assert any(fragment in e for e in errors), errors


def test_production_requires_a_bcrypt_floor():
    assert parse_security_options({"BCRYPT_ROUNDS": "9"}, production=True)[1] == [
        "BCRYPT_ROUNDS must be at least 10 in production"
    ]
    assert parse_security_options({"BCRYPT_ROUNDS": "10"}, production=True)[1] == []
    assert parse_security_options({"BCRYPT_ROUNDS": "6"}, production=False)[1] == []


@pytest.mark.parametrize("value", ["*", "https://a.example, *", " * "])
def test_production_refuses_a_wildcard_cors_origin(value):
    _, errors = parse_security_options({"CORS_ORIGINS": value}, production=True)

    assert any("CORS_ORIGINS" in e for e in errors)
    assert parse_security_options({"CORS_ORIGINS": value}, production=False)[1] == []
    assert parse_security_options({"CORS_ORIGINS": "https://a.example"}, production=True)[1] == []


def test_startup_reports_every_violation_at_once(monkeypatch):
    monkeypatch.setenv("BCRYPT_ROUNDS", "99")
    monkeypatch.setenv("MAX_CONTENT_LENGTH", "tiny")

    with pytest.raises(RuntimeError) as exc:
        create_app("testing")

    assert "BCRYPT_ROUNDS" in str(exc.value) and "MAX_CONTENT_LENGTH" in str(exc.value)


def test_production_startup_refuses_a_wildcard_origin(monkeypatch, production_redis):
    monkeypatch.setattr(ProductionConfig, "SECRET_KEY", "k3Jx9QvT2mZp7WcR5nHs8LdY4bFg6AeU")
    monkeypatch.setattr(ProductionConfig, "JWT_SECRET_KEY", "Pq7Ve2Ns9Xa4Rm6Tb3Wz8Hd5Jc1Gy0Lf")
    monkeypatch.setattr(ProductionConfig, "SQLALCHEMY_DATABASE_URI", "sqlite:///:memory:")
    monkeypatch.setenv("CORS_ORIGINS", "*")

    with pytest.raises(RuntimeError, match="CORS_ORIGINS"):
        create_app("production")


# ── effect ───────────────────────────────────────────────────────────────────


def test_oversized_body_gets_a_json_413(monkeypatch):
    monkeypatch.setenv("MAX_CONTENT_LENGTH", "2048")
    app = create_app("testing")
    with app.app_context():
        db.create_all()
    client = app.test_client()
    try:
        big = client.post("/api/v1/auth/login", json={"username": "x" * 5000, "password": "y"})
        small = client.post("/api/v1/auth/login", json={"username": "x", "password": "y"})

        assert big.status_code == 413
        assert big.json == {"error": "Request body too large", "max_bytes": 2048}
        assert small.status_code == 401
    finally:
        with app.app_context():
            db.drop_all()
            db.engine.dispose()


def test_default_limit_is_one_mebibyte(app):
    assert app.config["MAX_CONTENT_LENGTH"] == 1024 * 1024


def _hash_cost(app):
    with app.app_context():
        user = User(email="a@x.com", username="a", full_name="A")
        user.set_password("password123")
        return user.password_hash.split("$")[2]


def test_bcrypt_cost_follows_the_setting(monkeypatch):
    monkeypatch.setenv("BCRYPT_ROUNDS", "6")

    assert _hash_cost(create_app("testing")) == "06"


def test_bcrypt_cost_defaults(monkeypatch):
    assert _hash_cost(create_app("testing")) == "04"  # the suite's fast default
    assert _hash_cost(create_app("development")) == "12"  # bcrypt's own default


def test_token_lifetimes_follow_the_settings(monkeypatch):
    monkeypatch.setenv("JWT_ACCESS_TOKEN_EXPIRES_SECONDS", "120")
    monkeypatch.setenv("JWT_REFRESH_TOKEN_EXPIRES_SECONDS", "600")
    app = create_app("testing")
    with app.app_context():
        db.create_all()
        team = Team(name="T")
        db.session.add(team)
        db.session.commit()
        user = User(email="a@x.com", username="alice", full_name="A", team_id=team.id)
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()

    try:
        body = app.test_client().post("/api/v1/auth/login", json={"username": "alice", "password": "password123"}).json

        def lifetime(token):
            claims = pyjwt.decode(token, options={"verify_signature": False})
            return claims["exp"] - claims["iat"]

        assert app.config["JWT_ACCESS_TOKEN_EXPIRES"] == timedelta(seconds=120)
        assert lifetime(body["access_token"]) == 120
        assert lifetime(body["refresh_token"]) == 600
    finally:
        with app.app_context():
            db.drop_all()
            db.engine.dispose()


def test_default_lifetimes(app):
    assert app.config["JWT_ACCESS_TOKEN_EXPIRES"] == timedelta(hours=1)
    assert app.config["JWT_REFRESH_TOKEN_EXPIRES"] == timedelta(days=30)


def test_cors_grants_nothing_by_default(client):
    response = client.get("/api/v1/auth/me", headers={"Origin": "https://evil.example"})

    assert "Access-Control-Allow-Origin" not in response.headers


def test_cors_grants_only_a_listed_origin(monkeypatch):
    monkeypatch.setattr(TestingConfig, "CORS_ORIGINS", ["https://console.example"])
    client = create_app("testing").test_client()

    allowed = client.get("/api/v1/auth/me", headers={"Origin": "https://console.example"})
    denied = client.get("/api/v1/auth/me", headers={"Origin": "https://evil.example"})

    assert allowed.headers.get("Access-Control-Allow-Origin") == "https://console.example"
    assert "Access-Control-Allow-Origin" not in denied.headers


def test_cors_lets_a_listed_origin_read_the_etag(monkeypatch):
    """Without Access-Control-Expose-Headers a browser hides ETag from another origin, so it cannot send If-Match."""
    monkeypatch.setattr(TestingConfig, "CORS_ORIGINS", ["https://console.example"])
    client = create_app("testing").test_client()

    allowed = client.get("/api/v1/auth/me", headers={"Origin": "https://console.example"})
    denied = client.get("/api/v1/auth/me", headers={"Origin": "https://evil.example"})

    assert allowed.headers.get("Access-Control-Expose-Headers") == "ETag"
    assert "Access-Control-Expose-Headers" not in denied.headers
