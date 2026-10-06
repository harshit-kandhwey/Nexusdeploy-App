"""G6: API key generation, hashing and resolution."""

from datetime import timedelta

import pytest

from src.extensions import db
from src.models.api_key import ApiKey
from src.models.team import Team
from src.models.types import utcnow
from src.models.user import User
from src.services.api_keys import KEY_PREFIX, generate_key, hash_key, resolve_api_key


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


def test_generate_key_has_the_prefix_and_is_long_and_random():
    a, b = generate_key(), generate_key()
    assert a.startswith(KEY_PREFIX) and b.startswith(KEY_PREFIX)
    assert a != b
    assert len(a) > len(KEY_PREFIX) + 30


def test_hash_key_is_deterministic_and_not_reversible_looking():
    plaintext = generate_key()
    assert hash_key(plaintext) == hash_key(plaintext)
    assert plaintext not in hash_key(plaintext)


def test_resolve_unknown_key_is_none(app):
    with app.app_context():
        assert resolve_api_key(f"{KEY_PREFIX}not-a-real-key") is None


def test_resolve_key_without_the_prefix_is_none_without_a_query(app):
    with app.app_context():
        assert resolve_api_key("some-other-format") is None


def test_resolve_empty_or_none_is_none(app):
    with app.app_context():
        assert resolve_api_key("") is None
        assert resolve_api_key(None) is None


def test_resolve_a_real_key_returns_it_and_stamps_last_used(app, owner):
    plaintext = generate_key()
    with app.app_context():
        key = ApiKey(user_id=owner, name="k", key_hash=hash_key(plaintext))
        db.session.add(key)
        db.session.commit()
        key_id = key.id

        resolved = resolve_api_key(plaintext)
        assert resolved is not None and resolved.id == key_id
        assert resolved.last_used_at is not None


def test_a_revoked_key_does_not_resolve(app, owner):
    plaintext = generate_key()
    with app.app_context():
        key = ApiKey(user_id=owner, name="k", key_hash=hash_key(plaintext))
        db.session.add(key)
        db.session.commit()
        from src.models.types import utcnow

        key.revoked_at = utcnow()
        db.session.commit()

        assert resolve_api_key(plaintext) is None


def _key_for(user_id, **fields):
    plaintext = generate_key()
    with_defaults = {"owner_token_version": 0, "expires_at": utcnow() + timedelta(days=30), **fields}
    db.session.add(ApiKey(user_id=user_id, name="k", key_hash=hash_key(plaintext), **with_defaults))
    db.session.commit()
    return plaintext


def test_an_unexpired_key_resolves(app, owner):
    with app.app_context():
        assert resolve_api_key(_key_for(owner)) is not None


def test_an_expired_key_does_not_resolve(app, owner):
    with app.app_context():
        assert resolve_api_key(_key_for(owner, expires_at=utcnow() - timedelta(seconds=1))) is None


def test_a_key_with_no_expiry_still_resolves(app, owner):
    """Rows written by an instance that predates the column have no expiry: they keep working."""
    with app.app_context():
        assert resolve_api_key(_key_for(owner, expires_at=None)) is not None


def test_a_key_stops_working_when_its_owners_token_version_moves_on(app, owner):
    """A password change or a deactivation bumps token_version: keys made before it are dead."""
    with app.app_context():
        plaintext = _key_for(owner)
        user = db.session.get(User, owner)
        user.token_version += 1
        db.session.commit()
        assert resolve_api_key(plaintext) is None


def test_an_expired_or_revoked_key_does_not_count_towards_the_cap(app, owner):
    from src.services.api_keys import active_key_count

    with app.app_context():
        _key_for(owner)
        _key_for(owner, expires_at=None)
        _key_for(owner, expires_at=utcnow() - timedelta(seconds=1))
        _key_for(owner, revoked_at=utcnow())

        assert active_key_count(owner) == 2


def test_last_used_is_stamped_once_then_not_again_inside_five_minutes(app, owner):
    with app.app_context():
        plaintext = _key_for(owner)
        key = resolve_api_key(plaintext)
        first = key.last_used_at
        assert first is not None

        resolve_api_key(plaintext)

        assert db.session.get(ApiKey, key.id).last_used_at == first


def test_last_used_is_stamped_again_after_five_minutes(app, owner):
    with app.app_context():
        plaintext = _key_for(owner, last_used_at=utcnow() - timedelta(minutes=6))

        key = resolve_api_key(plaintext)

        assert utcnow() - key.last_used_at < timedelta(minutes=1)
