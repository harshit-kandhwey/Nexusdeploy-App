"""The local dev runner listens on loopback only, and does not start outside ENV=development: it runs the
Werkzeug debugger when DEBUG is on, which is a remote code console for anyone who can reach the port."""

from unittest.mock import MagicMock, patch

import pytest

from src import run


def test_it_refuses_to_start_outside_development(monkeypatch, capsys):
    monkeypatch.setenv("ENV", "production")
    with patch.object(run, "create_app") as build:
        assert run.main() == 2
    build.assert_not_called()
    assert "ENV=development" in capsys.readouterr().err


def test_it_listens_on_loopback_only(monkeypatch):
    monkeypatch.setenv("ENV", "development")
    app = MagicMock()
    app.config = {"DEBUG": False}
    with patch.object(run, "create_app", return_value=app):
        assert run.main() == 0
    app.run.assert_called_once_with(host="127.0.0.1", port=5000, debug=False)


@pytest.mark.parametrize("value", ["0.0.0.0", "::"])
def test_no_all_interfaces_address_is_used(value):
    assert run.HOST != value
