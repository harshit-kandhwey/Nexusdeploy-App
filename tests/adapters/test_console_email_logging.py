"""The console email backend logs to stdout, which reaches the log aggregator. Its
body carries password-reset and verification tokens, so the body is not logged by default."""

import logging

from src.adapters.email.console import ConsoleEmailBackend

TOKEN_BODY = "Use this to reset: abc123-live-reset-token\nThis is valid for 30 minutes."


def test_the_body_and_its_token_are_not_logged_by_default(caplog):
    with caplog.at_level(logging.INFO):
        ConsoleEmailBackend().send("person@example.test", "Reset your password", TOKEN_BODY)

    assert "abc123-live-reset-token" not in caplog.text
    assert "Reset your password" in caplog.text
    assert f"body_length={len(TOKEN_BODY)}" in caplog.text


def test_the_body_is_logged_only_when_explicitly_enabled(caplog):
    with caplog.at_level(logging.INFO):
        ConsoleEmailBackend(show_body=True).send("person@example.test", "Reset your password", TOKEN_BODY)

    assert "abc123-live-reset-token" in caplog.text
