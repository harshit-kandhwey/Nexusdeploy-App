"""Numeric and enumerated settings are parsed once, at startup, and every bad value is named.

Before, a bare int() in a Config class body raised a ValueError at import for a typo such as SMTP_PORT=abc,
before logging was configured and without naming the setting's purpose.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src import create_app
from src.config import Config
from src.config.env import ENV_DEFAULTS, INT_SETTINGS, parse_env_settings

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_defaults_are_what_the_config_class_holds():
    for name, default in ENV_DEFAULTS.items():
        assert getattr(Config, name) == default, name


def test_nothing_set_returns_nothing_and_no_errors():
    assert parse_env_settings({}) == ({}, [])


def test_blank_values_count_as_unset():
    assert parse_env_settings({"SMTP_PORT": "  ", "STORAGE_S3_SSE": ""}) == ({}, [])


def test_valid_values_are_returned_as_numbers():
    values, errors = parse_env_settings({"SMTP_PORT": " 587 ", "ATTACHMENT_QUOTA_BYTES": "2048"})
    assert errors == []
    assert values == {"SMTP_PORT": 587, "ATTACHMENT_QUOTA_BYTES": 2048}


@pytest.mark.parametrize("raw", ["abc", "1.5", "12x", "0x10", "٣", "--1"])
def test_a_value_that_is_not_an_integer_is_named(raw):
    values, errors = parse_env_settings({"CLAMAV_PORT": raw})
    assert values == {}
    assert errors == [f"CLAMAV_PORT must be an integer, got {raw!r}"]


@pytest.mark.parametrize("raw", ["1_0", "+5", "1__0", "1 0", "٣٣", "-1_0", "_1", "1_"])
def test_python_only_integer_spellings_are_rejected(raw):
    values, errors = parse_env_settings({"SMTP_PORT": raw})
    assert values == {}
    assert errors == [f"SMTP_PORT must be an integer, got {raw!r}"]


@pytest.mark.parametrize("raw, expected", [("25", 25), ("007", 7), ("00025", 25), (" 587 ", 587)])
def test_plain_decimal_integers_are_accepted(raw, expected):
    assert parse_env_settings({"SMTP_PORT": raw}) == ({"SMTP_PORT": expected}, [])


def test_a_plain_negative_integer_reaches_the_range_check():
    _values, errors = parse_env_settings({"NOTIFICATION_RETENTION_DAYS": "-3"})
    assert errors == ["NOTIFICATION_RETENTION_DAYS must be at least 1, got -3"]


@pytest.mark.parametrize(
    "name, raw, bound",
    [
        ("SMTP_PORT", "0", "between 1 and 65535"),
        ("SMTP_PORT", "65536", "between 1 and 65535"),
        ("DUE_SOON_WINDOW_HOURS", "0", "at least 1"),
        ("NOTIFICATION_RETENTION_DAYS", "-5", "at least 1"),
        ("HEALTH_CACHE_SECONDS", "-1", "between 0 and 3600"),
        ("HEALTH_CACHE_SECONDS", "3601", "between 0 and 3600"),
        ("ATTACHMENT_UPLOADS_PER_HOUR", "0", "at least 1"),
    ],
)
def test_a_value_out_of_range_is_named(name, raw, bound):
    _values, errors = parse_env_settings({name: raw})
    assert errors == [f"{name} must be {bound}, got {int(raw)}"]


def test_the_range_edges_are_accepted():
    values, errors = parse_env_settings({"SMTP_PORT": "65535", "HEALTH_CACHE_SECONDS": "0", "CLAMAV_PORT": "1"})
    assert errors == []
    assert values == {"SMTP_PORT": 65535, "HEALTH_CACHE_SECONDS": 0, "CLAMAV_PORT": 1}


def test_every_bad_value_is_reported_at_once():
    _values, errors = parse_env_settings({"SMTP_PORT": "abc", "CLAMAV_PORT": "0", "STORAGE_S3_SSE": "rot13"})
    assert len(errors) == 3


def test_every_integer_setting_has_a_default_inside_its_own_range():
    for name, (default, minimum, maximum) in INT_SETTINGS.items():
        assert default >= minimum and (maximum is None or default <= maximum), name


def test_the_server_side_encryption_mode_is_checked_at_startup():
    _values, errors = parse_env_settings({"STORAGE_S3_SSE": "aes256"})
    assert errors == ["STORAGE_S3_SSE must be one of AES256, aws:kms, aws:kms:dsse, got 'aes256'"]
    assert parse_env_settings({"STORAGE_S3_SSE": "aws:kms"})[0] == {"STORAGE_S3_SSE": "aws:kms"}


def test_a_default_key_life_longer_than_the_maximum_is_refused():
    _values, errors = parse_env_settings({"API_KEY_DEFAULT_DAYS": "400"})
    assert errors == ["API_KEY_DEFAULT_DAYS must not be longer than API_KEY_MAX_DAYS"]
    assert parse_env_settings({"API_KEY_DEFAULT_DAYS": "400", "API_KEY_MAX_DAYS": "500"})[1] == []


def test_create_app_names_every_bad_setting(monkeypatch):
    monkeypatch.setenv("SMTP_PORT", "abc")
    monkeypatch.setenv("CLAMAV_PORT", "0")
    with pytest.raises(RuntimeError) as exc:
        create_app("testing")
    message = str(exc.value)
    assert "SMTP_PORT must be an integer, got 'abc'" in message
    assert "CLAMAV_PORT must be between 1 and 65535, got 0" in message


def test_create_app_applies_a_valid_setting(monkeypatch):
    monkeypatch.setenv("ATTACHMENT_QUOTA_BYTES", "4096")
    monkeypatch.setenv("STORAGE_S3_SSE", "AES256")
    app = create_app("testing")
    assert app.config["ATTACHMENT_QUOTA_BYTES"] == 4096
    assert app.config["STORAGE_S3_SSE"] == "AES256"


def test_an_unset_setting_keeps_the_class_default(monkeypatch):
    monkeypatch.delenv("ATTACHMENT_QUOTA_BYTES", raising=False)
    assert create_app("testing").config["ATTACHMENT_QUOTA_BYTES"] == 1024**3


def test_an_invalid_health_rate_limit_stops_startup(monkeypatch):
    monkeypatch.setenv("HEALTH_RATE_LIMIT", "often")
    with pytest.raises(RuntimeError, match="HEALTH_RATE_LIMIT is not a valid rate limit"):
        create_app("testing")


def test_a_bad_number_no_longer_fails_at_import():
    env = {**os.environ, "SMTP_PORT": "abc", "CLAMAV_PORT": "abc"}
    result = subprocess.run(
        [sys.executable, "-c", "import src.config"], cwd=REPO_ROOT, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
