"""What makes an API key usable: not revoked, not expired, made since its owner's token version last moved.

A key written by an instance from before keys expired has no expiry; it counts as created_at plus the default
life instead of living forever. Only usable keys count towards a user's cap, so keys a password change already
killed do not block creating a new one.
"""

from datetime import timedelta

import pytest

from src.extensions import db
from src.models.api_key import ApiKey
from src.models.team import Team
from src.models.types import utcnow
from src.models.user import User
from src.services.api_keys import active_key_count, generate_key, hash_key, resolve_api_key


@pytest.fixture
def owner(app):
    with app.app_context():
        team = Team(name="Keys Team")
        db.session.add(team)
        db.session.commit()
        user = User(email="owner@x.com", username="owner", full_name="Owner", team_id=team.id)
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
        return user.id


def _key(owner_id, *, age_days=0, expires_in_days=None, revoked=False, version=0):
    plaintext = generate_key()
    created = utcnow() - timedelta(days=age_days)
    key = ApiKey(
        user_id=owner_id,
        name="k",
        key_hash=hash_key(plaintext),
        created_at=created,
        expires_at=None if expires_in_days is None else utcnow() + timedelta(days=expires_in_days),
        revoked_at=utcnow() if revoked else None,
        owner_token_version=version,
    )
    db.session.add(key)
    db.session.commit()
    return plaintext


def test_a_key_with_no_expiry_lives_the_default_period_from_its_creation(app, owner):
    default = app.config["API_KEY_DEFAULT_DAYS"]
    with app.app_context():
        recent = _key(owner, age_days=default - 1)
        old = _key(owner, age_days=default + 1)
        assert resolve_api_key(recent) is not None
        assert resolve_api_key(old) is None


def test_the_default_period_follows_the_setting(app, owner):
    app.config["API_KEY_DEFAULT_DAYS"] = 5
    with app.app_context():
        assert resolve_api_key(_key(owner, age_days=4)) is not None
        assert resolve_api_key(_key(owner, age_days=6)) is None


def test_an_explicit_expiry_still_wins_over_the_default(app, owner):
    with app.app_context():
        far = _key(owner, age_days=400, expires_in_days=30)
        assert resolve_api_key(far) is not None


def test_only_usable_keys_count_towards_the_cap(app, owner):
    default = app.config["API_KEY_DEFAULT_DAYS"]
    with app.app_context():
        _key(owner)  # live
        _key(owner, expires_in_days=10)  # live
        _key(owner, revoked=True)  # revoked
        _key(owner, expires_in_days=-1)  # expired
        _key(owner, age_days=default + 5)  # no expiry, past the default life
        user = db.session.get(User, owner)
        user.token_version += 1  # a password change: the three keys above made at version 0 are now dead
        db.session.commit()
        _key(owner, version=user.token_version)  # made after the change
        assert active_key_count(owner) == 1


def test_keys_killed_by_a_password_change_do_not_block_a_new_one(client, app, owner):
    app.config["API_KEY_MAX_ACTIVE"] = 2
    with app.app_context():
        _key(owner)
        _key(owner)
        user = db.session.get(User, owner)
        user.token_version += 1
        db.session.commit()
    token = client.post("/api/v1/auth/login", json={"username": "owner", "password": "password123"}).get_json()[
        "access_token"
    ]
    r = client.post("/api/v1/api-keys", json={"name": "fresh"}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 201


def test_expires_in_days_is_in_the_documented_request_schema(client):
    spec = client.get("/apispec_1.json").get_json()
    parameters = spec["paths"]["/api/v1/api-keys"]["post"]["parameters"]
    properties = next(p for p in parameters if p.get("in") == "body")["schema"]["properties"]
    assert properties["expires_in_days"]["type"] == "integer"
    assert "default" in properties["expires_in_days"]["description"].lower()
