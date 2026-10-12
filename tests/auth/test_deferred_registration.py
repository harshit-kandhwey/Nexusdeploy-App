"""Registration is two steps and the first one reveals nothing.

POST /auth/register stores nothing and answers 202 whatever the address or name, so it cannot be used to ask whether
an account exists. The address is emailed: a link that creates the account when it is used (with the password chosen
then), or, if the address or the name is already in use, a note saying so, which only the address's owner reads.
"""

from unittest.mock import patch

import pytest
from conftest import complete_registration
from sqlalchemy import func

from src import extensions
from src.extensions import db
from src.models.audit_log import AuditLog
from src.models.user import User
from src.services import account_tokens
from src.tasks.email_tasks import send_registration_email

BODY = {"email": "new@example.com", "username": "newuser", "full_name": "New User"}
GET_BACKEND = "src.tasks.email_tasks.get_email_backend"


def _start(client, **overrides):
    return client.post("/api/v1/auth/register", json={**BODY, **overrides})


def _token(**fields):
    claims = {"email": BODY["email"], "username": BODY["username"], "full_name": BODY["full_name"], **fields}
    return account_tokens.make_registration_token(claims["email"], claims["username"], claims["full_name"])


# ── step one: nothing is stored, nothing is revealed ──────────────────────────────────────────────────


def test_starting_a_registration_answers_202_and_creates_nobody(app, client, account_email_queue):
    r = _start(client)

    assert r.status_code == 202 and "email" in r.get_json()["message"].lower()
    with app.app_context():
        assert User.query.count() == 0
    account_email_queue["registration"].assert_called_once_with("new@example.com", "newuser", "New User")


def test_the_identifiers_are_lowercased_before_they_are_queued(client, account_email_queue):
    _start(client, email="Mixed@Example.COM", username="MixedCase")
    account_email_queue["registration"].assert_called_once_with("mixed@example.com", "mixedcase", "New User")


def test_a_fresh_address_a_taken_address_and_a_taken_name_all_get_the_same_answer(client, auth_headers):
    fresh = _start(client)
    taken_email = _start(client, email="test@test.com", username="somebodyelse")
    taken_name = _start(client, email="another@example.com", username="testuser")

    assert fresh.status_code == taken_email.status_code == taken_name.status_code == 202
    assert fresh.get_json() == taken_email.get_json() == taken_name.get_json()


def test_the_request_does_not_look_the_address_up(app, client, auth_headers):
    """The lookup happens in the worker; the request handler runs no query against the users table."""
    from sqlalchemy import event

    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", record)
    try:
        with app.app_context():
            client.post("/api/v1/auth/register", json={"email": "test@test.com", "username": "testuser"})
    finally:
        event.remove(db.engine, "before_cursor_execute", record)

    assert not [s for s in statements if "FROM users" in s]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"email": "new@example.com"},
        {"username": "newuser"},
        {"email": "not-an-email", "username": "newuser"},
        {"email": "new@example.com", "username": "a b"},
    ],
)
def test_a_malformed_request_is_still_a_400(client, account_email_queue, body):
    assert client.post("/api/v1/auth/register", json=body).status_code == 400
    account_email_queue["registration"].assert_not_called()


def test_a_password_sent_with_the_request_is_ignored(app, client):
    r = _start(client, password="x")  # it is chosen later, so this one is not even checked
    assert r.status_code == 202
    with app.app_context():
        assert User.query.count() == 0


def test_one_email_per_address_per_interval(client, account_email_queue):
    _start(client)
    _start(client)
    assert account_email_queue["registration"].call_count == 1

    _start(client, email="someone.else@example.com")
    assert account_email_queue["registration"].call_count == 2


def test_a_different_user_name_for_the_same_address_is_not_dropped(client, account_email_queue):
    """An attacker's first request must not suppress the owner's own (or a corrected) request for ten minutes."""
    _start(client, username="support_team", full_name="Official Support")
    _start(client, username="otherchoice")
    _start(client, username="otherchoice")  # an identical repeat is still suppressed

    queued = [call.args for call in account_email_queue["registration"].call_args_list]
    assert queued == [
        ("new@example.com", "support_team", "Official Support"),
        ("new@example.com", "otherchoice", "New User"),
    ]


def test_one_address_gets_at_most_three_registration_emails_per_interval(client, account_email_queue):
    answers = [_start(client, username=f"name{i}") for i in range(4)]
    _start(client, username="name0")  # an identical repeat adds nothing

    assert account_email_queue["registration"].call_count == 3
    assert {r.status_code for r in answers} == {202}
    assert len({r.get_data() for r in answers}) == 1  # the same answer whether or not the mail was queued


def _addr_key():
    keys = list(extensions.redis_client.scan_iter("register_email:addr:*"))
    assert len(keys) == 1
    return keys[0]


def test_a_request_the_ceiling_rejected_leaves_no_pair_marker(client, account_email_queue):
    for i in range(4):
        _start(client, username=f"name{i}")
    assert account_email_queue["registration"].call_count == 3

    extensions.redis_client.delete(_addr_key())  # the ceiling window resets
    _start(client, username="name3")  # the rejected one, again

    assert account_email_queue["registration"].call_count == 4
    assert account_email_queue["registration"].call_args.args[1] == "name3"


def test_an_identical_repeat_does_not_consume_the_ceiling(client, account_email_queue):
    for _ in range(5):
        _start(client, username="name0")
    assert extensions.redis_client.get(_addr_key()) in (b"1", "1")
    for i in (1, 2):
        _start(client, username=f"name{i}")
    assert account_email_queue["registration"].call_count == 3


def test_the_ceiling_counter_always_has_a_ttl(client):
    _start(client, username="name0")
    key = _addr_key()
    assert 0 < extensions.redis_client.ttl(key) <= 600
    _start(client, username="name1")
    _start(client, username="name2")
    _start(client, username="name3")  # over the ceiling: still has its ttl
    assert 0 < extensions.redis_client.ttl(key) <= 600


def test_the_register_script_sets_the_ttl_and_repairs_a_counter_that_has_none(app):
    from src.api.v1 import auth

    client = extensions.redis_client
    addr, pair = "register_email:addr:scripttest", "register_email:scripttest"
    client.delete(addr, pair)
    try:
        # one atomic step: the first increment carries its ttl, and the pair marker is set on acceptance
        assert client.eval(auth._REGISTER_SCRIPT, 2, addr, pair, 3, 600) == 1
        assert 0 < client.ttl(addr) <= 600 and 0 < client.ttl(pair) <= 600
        # the pair now exists: an identical repeat counts nothing
        assert client.eval(auth._REGISTER_SCRIPT, 2, addr, pair, 3, 600) == -1
        assert int(client.get(addr)) == 1
        # a counter without a ttl (left by a crash between the old INCR and EXPIRE) is given one, not kept forever
        client.delete(pair)
        client.set(addr, 2)
        assert client.ttl(addr) == -1
        assert client.eval(auth._REGISTER_SCRIPT, 2, addr, pair, 3, 600) == 3
        assert 0 < client.ttl(addr) <= 600
    finally:
        client.delete(addr, pair)


def test_the_ceiling_is_per_address(client, account_email_queue):
    for i in range(4):
        _start(client, username=f"name{i}")
    _start(client, email="someone.else@example.com", username="name9")
    assert account_email_queue["registration"].call_count == 4


def test_without_redis_the_ceiling_is_skipped(client, account_email_queue):
    with patch.object(extensions, "redis_client", None):
        for i in range(5):
            _start(client, username=f"name{i}")
    assert account_email_queue["registration"].call_count == 5


def test_the_throttle_keys_hold_no_address_or_user_name(client):
    _start(client)
    keys = [k.decode() if isinstance(k, bytes) else k for k in extensions.redis_client.scan_iter("register_email:*")]
    assert keys
    assert all("new@example.com" not in k and "newuser" not in k for k in keys)
    ttls = [extensions.redis_client.ttl(k) for k in keys]
    assert all(0 < t <= 600 for t in ttls)


def test_a_broker_failure_does_not_change_the_answer(client, account_email_queue):
    account_email_queue["registration"].side_effect = ConnectionError("broker down")
    r = _start(client)
    assert r.status_code == 202


def test_without_redis_the_throttle_is_skipped(client, account_email_queue):
    with patch.object(extensions, "redis_client", None):
        _start(client)
        _start(client)
    assert account_email_queue["registration"].call_count == 2


# ── step two: the worker's email ──────────────────────────────────────────────────────────────────────


def _sent(app, *args):
    """Run the task and return (to, subject, body) of the one email it sent."""
    with app.app_context(), patch(GET_BACKEND) as backend:
        send_registration_email(*args)
    backend.return_value.send.assert_called_once()
    return backend.return_value.send.call_args.args


def test_a_new_address_gets_the_link_that_creates_the_account(app):
    to, subject, body = _sent(app, "new@example.com", "newuser", "New User")

    assert to == "new@example.com" and "account" in subject.lower()
    token = body.split("Your token: ", 1)[1].split("\n", 1)[0]
    with app.app_context():
        assert account_tokens.registration_from_token(token) == ("new@example.com", "newuser", "New User")


def test_the_email_names_the_account_the_link_will_create(app):
    _, _, body = _sent(app, "new@example.com", "support_team", "Official Support")

    assert "User name: support_team" in body
    assert "Official Support" not in body and "Display name" not in body
    assert "If this is not the name you chose, do not use this link." in body


def test_a_display_name_with_text_in_it_is_not_echoed_in_the_email(app):
    _, _, body = _sent(app, "new@example.com", "newuser", "see https://evil.example to log in")

    assert "evil.example" not in body
    assert "User name: newuser" in body and "do not use this link" in body
    token = body.split("Your token: ", 1)[1].split("\n", 1)[0]
    with app.app_context():  # the name still travels in the signed token
        assert account_tokens.registration_from_token(token)[2] == "see https://evil.example to log in"


def test_the_link_template_is_used_when_one_is_set(app):
    app.config["REGISTRATION_URL"] = "https://app.example.test/register#token={token}"
    _, _, body = _sent(app, "new@example.com", "newuser", "")
    assert "https://app.example.test/register#token=" in body and "Your token:" not in body


def test_an_address_that_has_an_account_is_told_so_and_gets_no_link(app, auth_headers):
    to, subject, body = _sent(app, "test@test.com", "someoneelse", "")

    assert to == "test@test.com" and "already have an account" in subject
    assert "token" not in body.lower().replace("password reset", "") and "http" not in body


def test_a_taken_user_name_is_reported_to_the_new_addresss_owner(app, auth_headers):
    to, subject, body = _sent(app, "fresh@example.com", "testuser", "")

    assert to == "fresh@example.com" and "not available" in subject
    assert "testuser" in body and "token" not in body.lower()


def test_an_email_failure_is_logged_not_raised(app, caplog):
    from src.adapters.email import EmailError

    with app.app_context(), patch(GET_BACKEND) as backend:
        backend.return_value.send.side_effect = EmailError("smtp down")
        send_registration_email("new@example.com", "newuser", "")
    assert "registration email send failed" in caplog.text and "new@example.com" not in caplog.text


# ── step three: using the link ────────────────────────────────────────────────────────────────────────


def test_using_the_link_creates_a_verified_account_with_the_chosen_password(app, client):
    r = client.post("/api/v1/auth/register/confirm", json={"token": _token(), "password": "chosen-password-1"})

    assert r.status_code == 201
    assert r.get_json()["user"]["username"] == "newuser" and r.get_json()["user"]["email_verified"] is True
    with app.app_context():
        user = User.query.filter_by(username="newuser").one()
        assert user.email == "new@example.com" and user.full_name == "New User" and user.role == "developer"
        assert user.email_verified_at is not None and user.check_password("chosen-password-1")
    login = client.post("/api/v1/auth/login", json={"username": "newuser", "password": "chosen-password-1"})
    assert login.status_code == 200


def test_the_account_creation_is_audited(app, client):
    client.post("/api/v1/auth/register/confirm", json={"token": _token(), "password": "chosen-password-1"})
    with app.app_context():
        row = AuditLog.query.filter_by(entity_type="user", action="created").one()
        assert row.user_id == row.entity_id


@pytest.mark.parametrize("password", ["short", "x" * 73 + "a1", ""])
def test_a_password_that_fails_the_policy_creates_nothing(app, client, password):
    r = client.post("/api/v1/auth/register/confirm", json={"token": _token(), "password": password})

    assert r.status_code == 400
    with app.app_context():
        assert User.query.count() == 0
    # and the link still works with a good one
    assert (
        client.post(
            "/api/v1/auth/register/confirm", json={"token": _token(), "password": "chosen-password-1"}
        ).status_code
        == 201
    )


@pytest.mark.parametrize("token", ["", "garbage", "a.b.c", "x" * 400])
def test_a_forged_or_malformed_token_is_a_400(app, client, token):
    r = client.post("/api/v1/auth/register/confirm", json={"token": token, "password": "chosen-password-1"})
    assert r.status_code == 400 and r.get_json() == {"error": "Invalid or expired token"}


def test_an_expired_token_is_a_400(app, client):
    token = _token()
    app.config["EMAIL_VERIFICATION_TTL_SECONDS"] = -1
    r = client.post("/api/v1/auth/register/confirm", json={"token": token, "password": "chosen-password-1"})
    assert r.status_code == 400


def test_a_token_of_another_purpose_is_refused(app, client, auth_headers):
    with app.app_context():
        user = User.query.filter_by(username="testuser").one()
        reset = account_tokens.make_password_reset_token(user)
        verify = account_tokens.make_email_verification_token(user)
    for token in (reset, verify):
        r = client.post("/api/v1/auth/register/confirm", json={"token": token, "password": "chosen-password-1"})
        assert r.status_code == 400


def test_the_link_works_once(app, client):
    body = {"token": _token(), "password": "chosen-password-1"}
    assert client.post("/api/v1/auth/register/confirm", json=body).status_code == 201

    again = client.post("/api/v1/auth/register/confirm", json=body)

    assert again.status_code == 409 and again.get_json() == {"error": "Email or username is not available"}
    with app.app_context():
        assert User.query.count() == 1


def test_a_name_taken_in_the_meantime_is_a_409_and_changes_nothing(app, client, auth_headers):
    r = client.post(
        "/api/v1/auth/register/confirm",
        json={"token": _token(username="testuser"), "password": "chosen-password-1"},
    )
    assert r.status_code == 409
    with app.app_context():
        assert User.query.filter(func.lower(User.email) == BODY["email"]).count() == 0


def test_a_token_cannot_be_used_to_choose_a_role(app, client):
    r = client.post(
        "/api/v1/auth/register/confirm",
        json={"token": _token(), "password": "chosen-password-1", "role": "admin", "is_active": False},
    )
    assert r.status_code == 201
    with app.app_context():
        assert User.query.filter_by(username="newuser").one().role == "developer"


def test_the_helper_the_other_tests_use_goes_through_both_steps(app, client):
    r = complete_registration(client, email="Helper@Example.com", username="Helper", password="password123")
    assert r.status_code == 201 and r.get_json()["user"]["username"] == "helper"
