"""SA-04: the development config no longer signs tokens with a literal that is in the public repository.

With SECRET_KEY / JWT_SECRET_KEY unset it takes a random value per process, so a development instance that is
reachable from a network cannot have a token forged against it. The testing config keeps its fixed keys.
"""

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LITERAL = "dev-secret-key-DO-NOT-USE-IN-PROD-32b"


def _keys(env_overrides, unset=("SECRET_KEY", "JWT_SECRET_KEY")):
    env = {k: v for k, v in os.environ.items() if k not in unset}
    env.update(env_overrides)
    code = (
        "from src.config import DevelopmentConfig as C, TestingConfig as T; "
        "print(C.SECRET_KEY, C.JWT_SECRET_KEY, T.SECRET_KEY, T.JWT_SECRET_KEY)"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.split()


def test_unset_keys_are_random_and_not_the_public_literal():
    secret, jwt_key, _, _ = _keys({})

    assert LITERAL not in (secret, jwt_key)
    assert len(secret) >= 32 and len(jwt_key) >= 32
    assert secret != jwt_key


def test_the_value_differs_between_processes():
    assert _keys({})[:2] != _keys({})[:2]


def test_configured_keys_are_used_as_given():
    secret, jwt_key, _, _ = _keys({"SECRET_KEY": "s" * 40, "JWT_SECRET_KEY": "j" * 40})

    assert (secret, jwt_key) == ("s" * 40, "j" * 40)


def test_the_jwt_key_follows_secret_key_when_only_that_is_set():
    secret, jwt_key, _, _ = _keys({"SECRET_KEY": "s" * 40}, unset=("JWT_SECRET_KEY",))

    assert (secret, jwt_key) == ("s" * 40, "s" * 40)


def test_the_testing_config_keeps_its_fixed_keys():
    _, _, secret, jwt_key = _keys({})

    assert secret == "testing-secret-key-not-used-anywhere-else"
    assert jwt_key == "testing-jwt-secret-key-not-used-anywhere-else"


def test_a_token_signed_with_the_old_literal_does_not_verify_in_development():
    env = {k: v for k, v in os.environ.items() if k not in ("SECRET_KEY", "JWT_SECRET_KEY", "DATABASE_URL")}
    env["ENV"] = "development"
    env["DATABASE_URL"] = "sqlite:///:memory:"
    code = (
        "import jwt\n"
        "from src import create_app\n"
        "from src.config import DevelopmentConfig\n"
        "app = create_app('development')\n"
        f"token = jwt.encode({{'sub': '1', 'jti': 'x', 'type': 'access', 'fresh': False}}, {LITERAL!r}, 'HS256',"
        " headers={'kid': 'primary'})\n"
        "r = app.test_client().get('/api/v1/auth/me', headers={'Authorization': 'Bearer ' + token})\n"
        "print(r.status_code)\n"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert result.stdout.split()[-1] == "422"
