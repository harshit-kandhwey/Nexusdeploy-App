import json
import urllib.error
import urllib.request
from unittest.mock import MagicMock, patch

from src.cli import smoke_test


def _mock_response(status, body_dict):
    resp = MagicMock()
    resp.status = status
    resp.read.return_value = json.dumps(body_dict).encode()
    resp.__enter__.return_value = resp
    return resp


def _opener(*responses):
    opener = MagicMock()
    opener.open.side_effect = list(responses)
    return opener


def test_main_fails_without_target(monkeypatch):
    monkeypatch.delenv("SMOKE_TEST_TARGET_URL", raising=False)
    monkeypatch.setenv("SMOKE_USER", "probe")
    monkeypatch.setenv("SMOKE_PASSWORD", "x")
    assert smoke_test.main() == 1


def test_main_fails_without_a_probe_password(monkeypatch):
    """The seed admin password is not a probe credential: without SMOKE_PASSWORD the check does not run."""
    monkeypatch.setenv("SMOKE_TEST_TARGET_URL", "http://10.0.0.1:5000")
    monkeypatch.delenv("SMOKE_PASSWORD", raising=False)
    monkeypatch.setenv("SEED_ADMIN_PASSWORD", "seed-admin-pw")
    with patch.object(smoke_test, "_OPENER") as opener:
        assert smoke_test.main() == 1
    opener.open.assert_not_called()


def test_main_succeeds_on_healthy_target_and_valid_probe_login(monkeypatch):
    monkeypatch.setenv("SMOKE_TEST_TARGET_URL", "http://10.0.0.1:5000")
    monkeypatch.setenv("SMOKE_USER", "smoke-probe")
    monkeypatch.setenv("SMOKE_PASSWORD", "probe-password")

    opener = _opener(_mock_response(200, {}), _mock_response(200, {"access_token": "abc123"}))
    with patch.object(smoke_test, "_OPENER", opener):
        assert smoke_test.main() == 0

    assert opener.open.call_count == 2
    assert opener.open.call_args_list[0].args[0] == "http://10.0.0.1:5000/health"
    sent_body = json.loads(opener.open.call_args_list[1].args[0].data)
    assert sent_body == {"username": "smoke-probe", "password": "probe-password"}


def test_main_fails_when_health_check_is_not_200(monkeypatch):
    monkeypatch.setenv("SMOKE_TEST_TARGET_URL", "http://10.0.0.1:5000")
    monkeypatch.setenv("SMOKE_USER", "smoke-probe")
    monkeypatch.setenv("SMOKE_PASSWORD", "probe-password")

    with patch.object(smoke_test, "_OPENER", _opener(_mock_response(503, {}))):
        assert smoke_test.main() == 1


def test_main_fails_when_login_response_has_no_access_token(monkeypatch):
    """Plant-confirmed: without this assertion, a 200 with an empty body would wrongly read as success."""
    monkeypatch.setenv("SMOKE_TEST_TARGET_URL", "http://10.0.0.1:5000")
    monkeypatch.setenv("SMOKE_USER", "smoke-probe")
    monkeypatch.setenv("SMOKE_PASSWORD", "probe-password")

    opener = _opener(_mock_response(200, {}), _mock_response(200, {"message": "ok but no token"}))
    with patch.object(smoke_test, "_OPENER", opener):
        assert smoke_test.main() == 1


def test_main_fails_on_401_invalid_credentials(monkeypatch):
    monkeypatch.setenv("SMOKE_TEST_TARGET_URL", "http://10.0.0.1:5000")
    monkeypatch.setenv("SMOKE_USER", "smoke-probe")
    monkeypatch.setenv("SMOKE_PASSWORD", "wrong-password")

    unauthorized = urllib.error.HTTPError(
        url="http://10.0.0.1:5000/api/v1/auth/login", code=401, msg="Unauthorized", hdrs=None, fp=None
    )
    with patch.object(smoke_test, "_OPENER", _opener(_mock_response(200, {}), unauthorized)):
        assert smoke_test.main() == 1


def test_main_fails_on_connection_error(monkeypatch):
    monkeypatch.setenv("SMOKE_TEST_TARGET_URL", "http://10.0.0.1:5000")
    monkeypatch.setenv("SMOKE_USER", "smoke-probe")
    monkeypatch.setenv("SMOKE_PASSWORD", "probe-password")

    with patch.object(smoke_test, "_OPENER", _opener(urllib.error.URLError("connection refused"))):
        assert smoke_test.main() == 1


def test_plain_http_to_a_public_host_is_refused(monkeypatch):
    monkeypatch.setenv("SMOKE_TEST_TARGET_URL", "http://api.example.com")
    monkeypatch.setenv("SMOKE_USER", "smoke-probe")
    monkeypatch.setenv("SMOKE_PASSWORD", "probe-password")
    with patch.object(smoke_test, "_OPENER") as opener:
        assert smoke_test.main() == 1
    opener.open.assert_not_called()


def test_redirects_are_not_followed():
    """A 307 would re-send the probe password to the host it names."""
    handler = smoke_test._NoRedirect()
    request = urllib.request.Request("http://10.0.0.1:5000/api/v1/auth/login", data=b"{}")
    assert handler.redirect_request(request, None, 307, "Temporary Redirect", {}, "http://evil.example/") is None


def test_main_fails_without_a_probe_user_instead_of_guessing_one(monkeypatch):
    """It used to default to "smoke-probe" while init_db created nothing unless SMOKE_USER was set."""
    monkeypatch.setenv("SMOKE_TEST_TARGET_URL", "http://10.0.0.1:5000")
    monkeypatch.delenv("SMOKE_USER", raising=False)
    monkeypatch.setenv("SMOKE_PASSWORD", "probe-password")
    with patch.object(smoke_test, "_OPENER") as opener:
        assert smoke_test.main() == 1
    opener.open.assert_not_called()
