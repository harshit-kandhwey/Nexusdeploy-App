"""docker-compose.yml interpolates POSTGRES_PASSWORD into DATABASE_URL, so the example value must be URL-safe."""

import re
from pathlib import Path

import pytest

ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"
URL_SAFE = re.compile(r"[A-Za-z0-9_-]+")


def postgres_password(env_text):
    """The value of the (uncommented) POSTGRES_PASSWORD line, or None."""
    match = re.search(r"^POSTGRES_PASSWORD=(.*?)\s*$", env_text, re.MULTILINE)
    return match.group(1) if match else None


def is_url_safe(value):
    return value is not None and URL_SAFE.fullmatch(value) is not None


@pytest.mark.parametrize(
    "password",
    ["p@ss", "a/b", "a:b", "100%41", "pa#ss", "what?", "has space", ""],
)
def test_the_check_rejects_a_url_unsafe_password(password):
    assert is_url_safe(postgres_password(f"POSTGRES_PASSWORD={password}\n")) is False


def test_the_check_accepts_letters_digits_dash_and_underscore():
    assert is_url_safe(postgres_password("POSTGRES_PASSWORD=Ab3-x_9\n")) is True


def test_env_example_postgres_password_keeps_the_database_url_valid():
    value = postgres_password(ENV_EXAMPLE.read_text(encoding="utf-8"))
    assert value is not None, "POSTGRES_PASSWORD is missing from .env.example"
    assert is_url_safe(value), f"{value!r} would break DATABASE_URL in docker-compose.yml"
