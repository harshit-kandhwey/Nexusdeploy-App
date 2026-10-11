import os
import subprocess
import sys
from pathlib import Path

import psycopg2
import pytest
from sqlalchemy.engine import make_url

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_URL = os.environ.get("TEST_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not TEST_URL.startswith("postgresql"), reason="needs a real PostgreSQL (set TEST_DATABASE_URL)"
)

RACE_DB = "nexusdeploy_test_initrace"


def _admin_connection():
    conn = psycopg2.connect(make_url(TEST_URL).render_as_string(hide_password=False).replace("+psycopg2", ""))
    conn.autocommit = True
    return conn


@pytest.fixture
def race_database():
    """An empty, disposable database that two init_db processes can fight over."""
    admin = _admin_connection()
    cur = admin.cursor()
    cur.execute(f'DROP DATABASE IF EXISTS "{RACE_DB}"')
    cur.execute(f'CREATE DATABASE "{RACE_DB}"')
    url = make_url(TEST_URL).set(database=RACE_DB).render_as_string(hide_password=False).replace("+psycopg2", "")
    yield url
    cur.execute(f'DROP DATABASE IF EXISTS "{RACE_DB}" WITH (FORCE)')
    admin.close()


def _start_init_db(url):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DB_", "SEED_")) and k != "TEST_DATABASE_URL"}
    env.update(
        DATABASE_URL=url,
        ENV="development",
        SQLALCHEMY_ECHO="false",
        FLASK_DEBUG="false",
        # the default seed passwords need a local database; the test one may be a container on another host name
        ALLOW_DEFAULT_SEED="true",
        PYTHONIOENCODING="utf-8",
    )
    return subprocess.Popen(
        [sys.executable, "-m", "src.init_db"],
        cwd=REPO_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
    )


def test_two_simultaneous_initialisers_both_succeed_and_seed_once(race_database):
    """A worker's start-up init and a pipeline's one-off init_db can run together on an empty database."""
    first, second = _start_init_db(race_database), _start_init_db(race_database)
    try:
        outputs = [p.communicate(timeout=120)[0] for p in (first, second)]
    finally:
        # A timeout must not leave two initialisers running against the database the fixture is about to drop.
        for process in (first, second):
            if process.poll() is None:
                process.kill()
                process.wait()

    assert [first.returncode, second.returncode] == [0, 0], "\n\n".join(outputs)

    conn = psycopg2.connect(race_database)
    cur = conn.cursor()
    cur.execute("SELECT count(*) FROM users")
    users = cur.fetchone()[0]
    cur.execute("SELECT count(*), count(DISTINCT name) FROM teams")
    teams, distinct_teams = cur.fetchone()
    conn.close()
    assert users == 4
    assert teams == distinct_teams == 2
