"""
F4: password reset and email verification.

Tokens are stateless and signed (services/account_tokens.py), so the properties worth pinning are
the ones a token can lose: single use, expiry, purpose, and the state it is bound to.
"""

import logging
from unittest.mock import MagicMock, patch

import pytest

from src.extensions import db
from src.models.types import utcnow
from src.models.user import User
from src.services import account_tokens
from src.tasks.email_tasks import send_password_reset_email, send_verification_email

RESET_REQUEST = "/api/v1/auth/password-reset/request"
RESET_CONFIRM = "/api/v1/auth/password-reset/confirm"
VERIFY_REQUEST = "/api/v1/auth/verify-email/request"
VERIFY_CONFIRM = "/api/v1/auth/verify-email/confirm"
NEW_PASSWORD = "a-brand-new-pass-1"


@pytest.fixture
def me(client, auth_headers):
    return client.get("/api/v1/auth/me", headers=auth_headers).json


def _user(user_id):
    return db.session.get(User, user_id)


def _reset_token(user_id):
    return account_tokens.make_password_reset_token(_user(user_id))


def _verify_token(user_id):
    return account_tokens.make_email_verification_token(_user(user_id))


def _login(client, password):
    return client.post("/api/v1/auth/login", json={"username": "testuser", "password": password})


# ── password reset: request ──────────────────────────────────────────────────


def test_requesting_a_reset_queues_an_email_by_user_id_only(client, me, account_email_queue):
    r = client.post(RESET_REQUEST, json={"email": "test@test.com"})

    assert r.status_code == 202
    # The token is made inside the task: a task's arguments sit in the broker.
    account_email_queue["reset"].assert_called_once_with(me["id"])


def test_the_email_is_matched_case_insensitively(client, me, account_email_queue):
    client.post(RESET_REQUEST, json={"email": "  TEST@Test.com "})

    account_email_queue["reset"].assert_called_once_with(me["id"])


def test_an_unknown_address_gets_the_same_answer_and_the_same_work(client, me, account_email_queue):
    known = client.post(RESET_REQUEST, json={"email": "test@test.com"})
    unknown = client.post(RESET_REQUEST, json={"email": "nobody@test.com"})

    assert (unknown.status_code, unknown.json) == (known.status_code, known.json)
    # One task per request, so the work (and its time) does not tell a registered address from another.
    # The placeholder id 0 is never a real user: the task does nothing for it.
    assert [c.args for c in account_email_queue["reset"].call_args_list] == [(me["id"],), (0,)]


def test_a_disabled_account_gets_the_same_answer_and_no_email(client, me, account_email_queue):
    user = _user(me["id"])
    user.is_active = False
    db.session.commit()

    r = client.post(RESET_REQUEST, json={"email": "test@test.com"})

    assert r.status_code == 202
    # The same placeholder as an unknown address: no task carries the disabled account's id.
    account_email_queue["reset"].assert_called_once_with(0)


def test_a_broker_failure_still_answers_202(client, me, account_email_queue, caplog):
    account_email_queue["reset"].side_effect = ConnectionError("broker down")

    with caplog.at_level(logging.ERROR):
        r = client.post(RESET_REQUEST, json={"email": "test@test.com"})

    assert r.status_code == 202
    assert "Could not queue send_password_reset_email" in caplog.text


def test_a_malformed_request_is_a_400(client):
    assert client.post(RESET_REQUEST, json={"email": "not-an-email"}).status_code == 400
    assert client.post(RESET_REQUEST, json={}).status_code == 400


# ── password reset: the email ────────────────────────────────────────────────


def _run_task(task, user_id):
    backend = MagicMock()
    with patch("src.tasks.email_tasks.get_email_backend", return_value=backend):
        result = task.run(user_id)
    return backend, result


def test_the_reset_email_carries_a_token_that_resets_the_password(client, me):
    backend, _ = _run_task(send_password_reset_email, me["id"])

    to, subject, body = backend.send.call_args.args
    assert to == "test@test.com"
    token = body.split("Your token: ")[1].splitlines()[0]
    assert client.post(RESET_CONFIRM, json={"token": token, "password": NEW_PASSWORD}).status_code == 200
    assert _login(client, NEW_PASSWORD).status_code == 200


def test_the_reset_email_uses_the_configured_link(app, client, me):
    app.config["PASSWORD_RESET_URL"] = "https://app.example.test/reset?t={token}"

    backend, _ = _run_task(send_password_reset_email, me["id"])

    body = backend.send.call_args.args[2]
    assert "https://app.example.test/reset?t=" in body
    assert "Your token:" not in body


def test_no_reset_email_for_a_disabled_account(client, me):
    user = _user(me["id"])
    user.is_active = False
    db.session.commit()

    backend, _ = _run_task(send_password_reset_email, me["id"])

    backend.send.assert_not_called()


def test_a_send_failure_is_logged_not_raised(client, me, caplog):
    from src.adapters.email import EmailError

    backend = MagicMock()
    backend.send.side_effect = EmailError("smtp down")
    with patch("src.tasks.email_tasks.get_email_backend", return_value=backend), caplog.at_level(logging.ERROR):
        send_password_reset_email.run(me["id"])

    assert "account email send failed" in caplog.text


# ── password reset: confirm ──────────────────────────────────────────────────


def test_a_valid_token_sets_the_password(client, me):
    r = client.post(RESET_CONFIRM, json={"token": _reset_token(me["id"]), "password": NEW_PASSWORD})

    assert r.status_code == 200
    assert _login(client, NEW_PASSWORD).status_code == 200
    assert _login(client, "password123").status_code == 401


def test_a_reset_token_works_once(client, me):
    token = _reset_token(me["id"])

    first = client.post(RESET_CONFIRM, json={"token": token, "password": NEW_PASSWORD})
    second = client.post(RESET_CONFIRM, json={"token": token, "password": "another-pass-22"})

    assert first.status_code == 200
    assert second.status_code == 400
    assert _login(client, NEW_PASSWORD).status_code == 200


def test_a_reset_token_stops_working_when_the_password_changes_another_way(client, me, auth_headers):
    token = _reset_token(me["id"])
    client.put(
        f"/api/v1/users/{me['id']}",
        headers=auth_headers,
        json={"current_password": "password123", "password": "changed-elsewhere-1"},
    )

    r = client.post(RESET_CONFIRM, json={"token": token, "password": NEW_PASSWORD})

    assert r.status_code == 400


def test_a_reset_ends_every_existing_session(client, me, auth_headers):
    refresh = _login(client, "password123").json["refresh_token"]

    client.post(RESET_CONFIRM, json={"token": _reset_token(me["id"]), "password": NEW_PASSWORD})

    assert client.get("/api/v1/auth/me", headers=auth_headers).status_code == 401
    assert client.post("/api/v1/auth/refresh", headers={"Authorization": f"Bearer {refresh}"}).status_code == 401


def test_an_expired_token_is_refused(app, client, me):
    token = _reset_token(me["id"])
    app.config["PASSWORD_RESET_TTL_SECONDS"] = -1

    r = client.post(RESET_CONFIRM, json={"token": token, "password": NEW_PASSWORD})

    assert r.status_code == 400
    assert _login(client, "password123").status_code == 200


@pytest.mark.parametrize("token", ["", "garbage", "a.b.c"])
def test_a_forged_token_is_refused(client, me, token):
    r = client.post(RESET_CONFIRM, json={"token": token, "password": NEW_PASSWORD})

    assert r.status_code == 400
    assert r.json == {"error": "Invalid or expired token"}


def test_a_verification_token_cannot_reset_a_password(client, me):
    r = client.post(RESET_CONFIRM, json={"token": _verify_token(me["id"]), "password": NEW_PASSWORD})

    assert r.status_code == 400


def test_a_reset_token_cannot_verify_an_email(client, me):
    r = client.post(VERIFY_CONFIRM, json={"token": _reset_token(me["id"])})

    assert r.status_code == 400


def test_a_password_that_fails_the_policy_is_a_400_and_keeps_the_token_usable(client, me):
    token = _reset_token(me["id"])

    weak = client.post(RESET_CONFIRM, json={"token": token, "password": "short"})
    good = client.post(RESET_CONFIRM, json={"token": token, "password": NEW_PASSWORD})

    assert weak.status_code == 400
    assert good.status_code == 200


def test_a_disabled_account_cannot_reset(client, me):
    token = _reset_token(me["id"])
    user = _user(me["id"])
    user.is_active = False
    db.session.commit()

    assert client.post(RESET_CONFIRM, json={"token": token, "password": NEW_PASSWORD}).status_code == 400


def test_a_reset_is_audited_and_clears_the_login_lockout(client, me):
    with patch("src.api.v1.auth.lockout.reset") as reset:
        client.post(RESET_CONFIRM, json={"token": _reset_token(me["id"]), "password": NEW_PASSWORD})

    reset.assert_called_once()
    assert reset.call_args.args[0] == "testuser"
    from src.models.audit_log import AuditLog

    assert AuditLog.query.filter_by(action="password_reset", entity_id=me["id"]).count() == 1


def test_a_reset_also_verifies_the_address(client, me):
    assert me["email_verified"] is False

    client.post(RESET_CONFIRM, json={"token": _reset_token(me["id"]), "password": NEW_PASSWORD})

    assert _user(me["id"]).email_verified_at is not None


# ── email verification ───────────────────────────────────────────────────────


def test_registering_queues_a_registration_email_and_no_verification_email(client, account_email_queue):
    r = client.post("/api/v1/auth/register", json={"email": "new@test.com", "username": "newuser"})

    assert r.status_code == 202
    account_email_queue["registration"].assert_called_once_with("new@test.com", "newuser", "")
    account_email_queue["verification"].assert_not_called()  # using the link proves the address


def test_registering_survives_a_broker_failure(client, account_email_queue):
    account_email_queue["registration"].side_effect = ConnectionError("broker down")

    r = client.post("/api/v1/auth/register", json={"email": "new@test.com", "username": "newuser"})

    assert r.status_code == 202


def test_an_account_created_through_the_link_is_already_verified(client):
    from conftest import complete_registration

    r = complete_registration(client, "new@test.com", "newuser", "password123")

    assert r.status_code == 201 and r.json["user"]["email_verified"] is True


def test_a_valid_token_verifies_the_address(client, me, auth_headers):
    r = client.post(VERIFY_CONFIRM, json={"token": _verify_token(me["id"])})

    assert r.status_code == 200
    assert client.get("/api/v1/auth/me", headers=auth_headers).json["email_verified"] is True


def test_a_verification_token_works_once_and_is_audited_once(client, me):
    from src.models.audit_log import AuditLog

    token = _verify_token(me["id"])
    first = client.post(VERIFY_CONFIRM, json={"token": token})
    stamp = _user(me["id"]).email_verified_at
    second = client.post(VERIFY_CONFIRM, json={"token": token})

    assert (first.status_code, second.status_code) == (200, 400)
    assert _user(me["id"]).email_verified_at == stamp
    assert AuditLog.query.filter_by(action="email_verified").count() == 1


def test_a_token_for_an_old_address_is_refused_after_the_address_changes(client, me):
    token = _verify_token(me["id"])
    user = _user(me["id"])
    user.email = "moved@test.com"
    db.session.commit()

    assert client.post(VERIFY_CONFIRM, json={"token": token}).status_code == 400


def test_an_expired_verification_token_is_refused(app, client, me):
    token = _verify_token(me["id"])
    app.config["EMAIL_VERIFICATION_TTL_SECONDS"] = -1

    assert client.post(VERIFY_CONFIRM, json={"token": token}).status_code == 400


def test_a_missing_token_is_a_400(client):
    assert client.post(VERIFY_CONFIRM, json={}).status_code == 400


def test_asking_for_another_verification_email_queues_one(client, me, auth_headers, account_email_queue):
    r = client.post(VERIFY_REQUEST, headers=auth_headers)

    assert r.status_code == 202
    account_email_queue["verification"].assert_called_once_with(me["id"])


def test_a_verified_user_is_told_so_and_no_email_is_queued(client, me, auth_headers, account_email_queue):
    client.post(VERIFY_CONFIRM, json={"token": _verify_token(me["id"])})

    r = client.post(VERIFY_REQUEST, headers=auth_headers)

    assert r.status_code == 200
    account_email_queue["verification"].assert_not_called()


def test_the_verification_email_carries_a_working_token(client, me, auth_headers):
    backend, _ = _run_task(send_verification_email, me["id"])

    body = backend.send.call_args.args[2]
    token = body.split("Your token: ")[1].splitlines()[0]
    assert client.post(VERIFY_CONFIRM, json={"token": token}).status_code == 200


def test_no_verification_email_for_an_already_verified_address(client, me):
    client.post(VERIFY_CONFIRM, json={"token": _verify_token(me["id"])})

    backend, _ = _run_task(send_verification_email, me["id"])

    backend.send.assert_not_called()


def test_each_purpose_signs_with_its_own_salt(client, me):
    """Independent of the payload shapes, which already differ: a token must not verify under the other salt."""
    reset, verify = _reset_token(me["id"]), _verify_token(me["id"])

    assert account_tokens._load(account_tokens._VERIFY_SALT, reset, 3600) is None
    assert account_tokens._load(account_tokens._RESET_SALT, verify, 3600) is None


def test_the_placeholder_user_id_sends_nothing_and_does_not_fail(app, account_email_queue):
    from unittest.mock import patch

    from src.tasks.email_tasks import send_password_reset_email

    with app.app_context(), patch("src.tasks.email_tasks.get_email_backend") as backend:
        assert send_password_reset_email(0) is None
    backend.return_value.send.assert_not_called()


def test_a_new_token_is_refused_once_the_address_is_already_verified(client, me):
    """Single use covers a token issued before the address was verified some other way (a password reset)."""
    token = _verify_token(me["id"])
    user = _user(me["id"])
    user.email_verified_at = utcnow()
    db.session.commit()

    assert client.post(VERIFY_CONFIRM, json={"token": token}).status_code == 400


def test_the_reset_fingerprint_is_32_hex_characters(me):
    fingerprint = account_tokens._password_fingerprint(_user(me["id"]))

    assert len(fingerprint) == 32 and set(fingerprint) <= set("0123456789abcdef")


def test_the_default_reset_lifetime_is_thirty_minutes():
    from src.config import Config

    assert Config.PASSWORD_RESET_TTL_SECONDS == 1800


def test_a_second_reset_request_for_one_address_queues_no_second_mail(client, account_email_queue):
    """Per address and interval, whoever asks: many clients cannot fill one mailbox, one client cannot either."""
    for _ in range(3):
        assert (
            client.post("/api/v1/auth/password-reset/request", json={"email": "someone@example.com"}).status_code == 202
        )
    assert account_email_queue["reset"].call_count == 1
    other = client.post("/api/v1/auth/password-reset/request", json={"email": "another@example.com"})
    assert other.status_code == 202
    assert account_email_queue["reset"].call_count == 2
