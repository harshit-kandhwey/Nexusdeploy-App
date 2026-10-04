"""G4: @mention parsing and resolution to real, same-team users."""

import pytest

from src.extensions import db
from src.models.team import Team
from src.models.user import User
from src.services.mentions import extract_mentioned_usernames, resolve_mentioned_users


def test_extract_mentioned_usernames_finds_all_of_them():
    content = "Hey @alice and @bob, can you check this?"
    assert extract_mentioned_usernames(content) == ["alice", "bob"]


def test_extract_mentioned_usernames_lowercases_and_dedupes():
    content = "@Alice please look, cc @alice again"
    assert extract_mentioned_usernames(content) == ["alice"]


def test_extract_mentioned_usernames_ignores_a_bare_at_sign():
    assert extract_mentioned_usernames("this costs $5 @ the store") == []


def test_extract_mentioned_usernames_handles_no_content():
    assert extract_mentioned_usernames("") == []
    assert extract_mentioned_usernames(None) == []


def test_extract_mentioned_usernames_stops_at_a_comma():
    assert extract_mentioned_usernames("cc @alice, and @bob") == ["alice", "bob"]


def test_extract_mentioned_usernames_a_trailing_period_is_part_of_the_username():
    """'.' is a valid username character (see validation.py's _USERNAME), so "@bob." at the
    end of a sentence is genuinely ambiguous -- this captures the period rather than guessing
    it away, the same tradeoff real products make. resolve_mentioned_users then simply finds
    no match for "bob." unless that literal username exists, so it costs nothing but a missed
    mention on a sloppy sentence ending."""
    assert extract_mentioned_usernames("cc @bob.") == ["bob."]


@pytest.fixture
def team_members(app):
    with app.app_context():
        team, other_team = Team(name="Mentions Team"), Team(name="Other Team")
        db.session.add_all([team, other_team])
        db.session.commit()

        alice = User(email="alice@x.com", username="alice", full_name="Alice", team_id=team.id)
        alice.set_password("password123")
        bob = User(email="bob@x.com", username="bob", full_name="Bob", team_id=team.id)
        bob.set_password("password123")
        outsider = User(email="out@x.com", username="outsider", full_name="Outsider", team_id=other_team.id)
        outsider.set_password("password123")
        db.session.add_all([alice, bob, outsider])
        db.session.commit()

        return {"team_id": team.id, "alice_id": alice.id, "bob_id": bob.id, "outsider_id": outsider.id}


def test_resolve_mentioned_users_finds_team_members(app, team_members):
    with app.app_context():
        users = resolve_mentioned_users("cc @alice and @bob", team_members["team_id"])
        assert {u.username for u in users} == {"alice", "bob"}


def test_resolve_mentioned_users_ignores_a_nonexistent_username(app, team_members):
    with app.app_context():
        users = resolve_mentioned_users("cc @alice and @nobody", team_members["team_id"])
        assert {u.username for u in users} == {"alice"}


def test_resolve_mentioned_users_ignores_a_different_teams_member(app, team_members):
    with app.app_context():
        users = resolve_mentioned_users("cc @outsider", team_members["team_id"])
        assert users == []


def test_resolve_mentioned_users_excludes_the_given_user(app, team_members):
    with app.app_context():
        users = resolve_mentioned_users(
            "cc @alice and @bob", team_members["team_id"], exclude_user_id=team_members["alice_id"]
        )
        assert {u.username for u in users} == {"bob"}


def test_resolve_mentioned_users_with_no_mentions_is_empty(app, team_members):
    with app.app_context():
        assert resolve_mentioned_users("no mentions here", team_members["team_id"]) == []


def test_an_email_address_is_not_a_mention():
    # "support@example.com" contains an @ after a word character: that is an address, not a mention.
    assert extract_mentioned_usernames("write to support@example.com today") == []


def test_a_mention_after_punctuation_still_counts():
    assert extract_mentioned_usernames("thanks (@alice) and @bob!") == ["alice", "bob"]
