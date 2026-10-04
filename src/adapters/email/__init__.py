"""Email adapter: selects an implementation of EmailBackend by EMAIL_BACKEND
(console default — logs instead of sending — or smtp)."""

from flask import current_app

from .base import EmailBackend, EmailError

__all__ = ["EmailBackend", "EmailError", "get_email_backend"]


def get_email_backend(app=None):
    """The app's EmailBackend, built once per app and cached on app.extensions."""
    app = app or current_app._get_current_object()
    if "email_backend" not in app.extensions:
        app.extensions["email_backend"] = _build(app)
    return app.extensions["email_backend"]


def _build(app):
    backend = app.config["EMAIL_BACKEND"]
    if backend == "console":
        from .console import ConsoleEmailBackend

        return ConsoleEmailBackend(show_body=app.config.get("CONSOLE_EMAIL_SHOW_BODY", False))
    if backend == "smtp":
        from .smtp import SMTPEmailBackend

        return SMTPEmailBackend(
            host=app.config["SMTP_HOST"],
            port=app.config["SMTP_PORT"],
            from_addr=app.config["EMAIL_FROM_ADDR"],
            username=app.config.get("SMTP_USER"),
            password=app.config.get("SMTP_PASSWORD"),
            use_tls=app.config["SMTP_USE_TLS"],
            circuit_breaker_threshold=app.config["CIRCUIT_BREAKER_FAILURE_THRESHOLD"],
            circuit_breaker_open_seconds=app.config["CIRCUIT_BREAKER_OPEN_SECONDS"],
        )
    raise ValueError(f"Unknown EMAIL_BACKEND: {backend!r}")
