"""
Database initialisation, run as a one-shot task
================================================
Three steps, in order:
  1. App DB user   — optional. Creates the limited-privilege role the app connects as,
                     using master credentials. Skipped when DB_APP_USER or DB_APP_PASSWORD
                     is unset (local development connects with DATABASE_URL directly).

  2. Schema        — runs the Alembic migrations (migrations/) via flask_migrate.upgrade()
                     under a Postgres advisory lock. Idempotent: a database already at
                     head is a no-op, and unlike db.create_all() it applies column and
                     type changes to existing tables. Safe to run on every deployment.

  3. Sample data   — seeds demo users only when the database has no users, and never when
                     ENV=production unless SEED_DB=true. Outside ENV=development it fails
                     closed unless every SEED_*_PASSWORD is provided.

Two-user DB pattern
-------------------
The database is provisioned with a master (admin) user whose credentials are used only
for admin operations, here. The app connects as a separate app user, DB_APP_USER, which
step 1 creates if it does not exist. The app user is not a superuser and cannot create
databases or roles, and it has no CREATE on the public schema: the migrations run as the
master user (step 2), so the master user owns the tables and the app user holds only SELECT,
INSERT, UPDATE and DELETE on them (and use of the sequences). It can neither drop a table nor
add an object. Tables an earlier deployment created as the app user are handed to the master
user in step 1. Without DB_APP_USER (local development) there is one user and the migrations
run as it.

Usage:
    python -m src.init_db                    (local)
    ENV=production python -m src.init_db     (deployed: the orchestrator runs this once
                                              before the service starts)

Environment variables read:
    ENV                → selects the config; unset means production
    DATABASE_URL       → app user connection string (used by Flask); also names the database
    DB_MASTER_USER     → master username, for step 1
    DB_MASTER_PASSWORD → master password, for step 1
    DB_APP_USER        → app username to create
    DB_APP_PASSWORD    → app password
    SEED_DB            → "true" allows seeding when ENV=production (default: false)
    SEED_*_PASSWORD    → admin / manager / developer seed passwords (required outside development)
"""

import os
from contextlib import contextmanager
from urllib.parse import urlparse

import psycopg2
from psycopg2 import errors, sql
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT, encrypt_password
from sqlalchemy.engine import make_url

from ..config import environment_name, resolve_sslmode

# Arbitrary fixed bigint identifying "schema migration" to pg_advisory_lock.
_MIGRATION_LOCK_KEY = 7263559001


@contextmanager
def _init_lock(db):
    """
    Serialize initialisers on PostgreSQL with a session-level advisory lock held
    on a dedicated connection, so a second caller blocks until the first
    finishes. Used for the schema upgrade and for seeding: both are
    check-then-act sequences that two simultaneous initialisers (a worker's
    start-up init and a pipeline's one-off task) would otherwise race. SQLite
    (tests/local) has no concurrent writers here, so it takes no lock.
    """
    if db.engine.dialect.name != "postgresql":
        yield
        return
    from sqlalchemy import text

    with db.engine.connect() as lock_conn:
        lock_conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": _MIGRATION_LOCK_KEY})
        try:
            yield
        finally:
            lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _MIGRATION_LOCK_KEY})


def _get_master_conn():
    """
    Build a psycopg2 connection using the master user.
    We derive the host/port/dbname from DATABASE_URL and swap in master creds.
    This avoids storing a separate MASTER_DATABASE_URL.
    """
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL environment variable is not set")

    parsed = urlparse(database_url)
    master_user = os.environ.get("DB_MASTER_USER")
    master_password = os.environ.get("DB_MASTER_PASSWORD")

    if not master_user or not master_password:
        raise RuntimeError("DB_MASTER_USER and DB_MASTER_PASSWORD must be set " "(injected by the orchestrator)")

    sslmode, sslmode_error = resolve_sslmode(os.environ, database_url, production=environment_name() == "production")
    if sslmode_error:
        raise RuntimeError(sslmode_error)

    conn = psycopg2.connect(
        host=parsed.hostname,
        port=parsed.port or 5432,
        dbname=parsed.path.lstrip("/").split("?")[0],  # strip ?sslmode=require if present
        user=master_user,
        password=master_password,
        connect_timeout=10,
        sslmode=sslmode,
    )
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    return conn


# relkind -> the ALTER statement that changes its owner. Sequences owned by a column follow their table.
_OWNER_ALTER = {
    "r": "ALTER TABLE {} OWNER TO {}",
    "p": "ALTER TABLE {} OWNER TO {}",
    "v": "ALTER VIEW {} OWNER TO {}",
    "m": "ALTER MATERIALIZED VIEW {} OWNER TO {}",
    "S": "ALTER SEQUENCE {} OWNER TO {}",
}


def _hand_over_owned_objects(cursor, app_user, master_user):
    """
    Move every table, view and free-standing sequence in schema public that the app role owns to the master
    user. An earlier deployment ran the migrations as the app role, so it owns them; the migrations now run as
    the master user, which can only alter what it owns. A no-op once done. Raises a RuntimeError naming the
    object when the master user may not take it (a non-superuser master that is not a member of the app role).
    """
    cursor.execute(
        "SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'S') "
        "AND c.relowner = (SELECT oid FROM pg_roles WHERE rolname = %s) "
        "AND NOT (c.relkind = 'S' AND EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'a')) "
        "ORDER BY c.relname",
        (app_user,),
    )
    owned = cursor.fetchall()
    if not owned:
        return
    # Taking ownership needs the privileges of the role that owns the object (USAGE; a superuser has them).
    # MEMBER is not that: from PostgreSQL 16 the role that created another holds it with ADMIN only, and must
    # still grant itself the membership. Before 16 an existing membership is the operator's: a second GRANT
    # would add nothing and the REVOKE below would take theirs away.
    cursor.execute(
        "SELECT pg_has_role(%s, %s, 'USAGE'), "
        "pg_has_role(%s, %s, 'MEMBER') AND current_setting('server_version_num')::int < 160000",
        (master_user, app_user, master_user, app_user),
    )
    has_privileges, keep_membership = cursor.fetchone()
    granted = False
    try:
        if not has_privileges and not keep_membership:
            try:
                cursor.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(app_user), sql.Identifier(master_user)))
                granted = True
            except errors.InsufficientPrivilege:
                pass  # the ALTER below fails too, with the explanation
        for name, kind in owned:
            try:
                cursor.execute(
                    sql.SQL(_OWNER_ALTER[kind]).format(sql.Identifier("public", name), sql.Identifier(master_user))
                )
            except errors.InsufficientPrivilege as exc:
                raise RuntimeError(
                    f'DB_MASTER_USER cannot take ownership of public."{name}" from "{app_user}" ({exc}). The '
                    "migrations run as the master user, so it must own the tables: use a superuser (or a role "
                    f'that is a member of "{app_user}") as DB_MASTER_USER, or run `ALTER TABLE ... OWNER TO` yourself.'
                ) from exc
        print(f'✓ {len(owned)} object(s) owned by "{app_user}" handed to "{master_user}"')
    finally:
        if granted:
            cursor.execute(sql.SQL("REVOKE {} FROM {}").format(sql.Identifier(app_user), sql.Identifier(master_user)))


def _create_role(cursor, conn, app_user, app_password):
    """
    CREATE USER without a password, then set it with a pre-hashed ALTER ROLE. A password in a statement is
    written to the server log by log_statement=all, or by the error log when the statement fails; a SCRAM
    verifier is useless to anyone who reads it. Statement logging is also switched off for this session when
    the server lets us (it needs a privilege some managed databases withhold).
    """
    cursor.execute(sql.SQL("CREATE USER {} NOSUPERUSER NOCREATEDB NOCREATEROLE LOGIN").format(sql.Identifier(app_user)))
    try:
        cursor.execute(sql.SQL("SET log_statement = 'none'"))
    except errors.InsufficientPrivilege:
        pass
    verifier = encrypt_password(app_password, app_user, scope=conn)
    cursor.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(app_user), sql.Literal(verifier)))
    print(f'✓ App DB user "{app_user}" created')


def create_app_user():
    """
    Create the limited-privilege app DB user if it doesn't already exist.
    The app user is not a superuser and cannot create databases or roles. It has
    SELECT/INSERT/UPDATE/DELETE on every table, USAGE on the sequences and USAGE on the
    public schema, but no CREATE: it neither owns the tables (the migrations run as the
    master user) nor can it drop them or add objects. Tables it owned from an earlier
    deployment are handed to the master user.

    Idempotent: safe to run multiple times.
    """
    app_user = os.environ.get("DB_APP_USER")
    app_password = os.environ.get("DB_APP_PASSWORD")

    if not app_user or not app_password:
        # In local development these may not be set — that's fine,
        # the app connects as the postgres superuser via DATABASE_URL directly.
        print("⚠️  DB_APP_USER / DB_APP_PASSWORD not set — skipping app user creation")
        print("   (Expected in local development, not in production)")
        return

    conn = None
    try:
        conn = _get_master_conn()
        cursor = conn.cursor()
        master_user = os.environ["DB_MASTER_USER"]

        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (app_user,))
        if cursor.fetchone():
            print(f'✓ App DB user "{app_user}" already exists')
        else:
            # psycopg2.sql.Identifier safely quotes the username as a PostgreSQL identifier,
            # preventing SQL injection via env vars.
            _create_role(cursor, conn, app_user, app_password)

        # All identifiers (dbname, app_user) go through sql.Identifier below.
        parsed = urlparse(os.environ["DATABASE_URL"])
        dbname = parsed.path.lstrip("/").split("?")[0]  # strip ?sslmode=require if present

        cursor.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(dbname), sql.Identifier(app_user))
        )

        # No CREATE: the migrations run as the master user (see the module docstring). Before PostgreSQL 15
        # every role has CREATE on public through PUBLIC, so that is revoked too.
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(app_user)))
        cursor.execute(sql.SQL("REVOKE CREATE ON SCHEMA public FROM {}").format(sql.Identifier(app_user)))
        cursor.execute(sql.SQL("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))

        _hand_over_owned_objects(cursor, app_user, master_user)

        cursor.execute(
            sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE " "ON ALL TABLES IN SCHEMA public TO {}").format(
                sql.Identifier(app_user)
            )
        )
        cursor.execute(
            sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(sql.Identifier(app_user))
        )

        # Tables the migrations create later (as the master user) are also accessible
        cursor.execute(
            sql.SQL(
                "ALTER DEFAULT PRIVILEGES IN SCHEMA public " "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}"
            ).format(sql.Identifier(app_user))
        )
        cursor.execute(
            sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA public " "GRANT USAGE, SELECT ON SEQUENCES TO {}").format(
                sql.Identifier(app_user)
            )
        )
        print(f'✓ Privileges granted to "{app_user}"')

        cursor.close()

    except Exception as e:
        print(f"❌ Failed to create app user: {e}")
        raise
    finally:
        # Guaranteed to run even if an exception is raised mid-way,
        # preventing a leaked master-user connection.
        if conn is not None:
            conn.close()


def master_database_url():
    """
    The URL the migrations connect with: DATABASE_URL with the master user's credentials, and the TLS mode the
    master connection uses. None when there is no separate app role (local development, one user) or the
    database is not PostgreSQL; the migrations then run on the app's own connection.
    """
    database_url = os.environ.get("DATABASE_URL") or ""
    master_user = os.environ.get("DB_MASTER_USER")
    master_password = os.environ.get("DB_MASTER_PASSWORD")
    if not (os.environ.get("DB_APP_USER") and os.environ.get("DB_APP_PASSWORD")):
        return None
    if not (master_user and master_password and database_url.startswith("postgresql")):
        return None
    sslmode, error = resolve_sslmode(os.environ, database_url, production=environment_name() == "production")
    if error:
        raise RuntimeError(error)
    url = make_url(database_url).set(username=master_user, password=master_password)
    return url.update_query_dict({"sslmode": sslmode}).render_as_string(hide_password=False)


def create_schema(app, migrations_url=None):
    """
    Bring the schema to the latest Alembic revision (migrations/), connecting with `migrations_url` when one
    is given (migrations/env.py reads it from MIGRATIONS_DATABASE_URI) and with the app's own connection
    otherwise.
    flask_migrate.upgrade() is idempotent — a database already at head is a
    no-op — and, unlike db.create_all(), applies real schema changes
    (new/altered columns) to existing tables, not just new tables.

    Alembic takes no lock of its own, and the one-shot task and a worker's
    start-up init can run at the same time, and would race the same DDL. On
    PostgreSQL the upgrade is serialized with a session-level advisory
    lock: a second caller blocks until the first finishes, then finds the
    database already at head and no-ops. SQLite (tests/local) has no concurrent
    writers here, so it skips the lock.
    """
    from flask_migrate import upgrade

    from ..extensions import db

    if migrations_url:
        app.config["MIGRATIONS_DATABASE_URI"] = migrations_url
    try:
        with app.app_context():
            with _init_lock(db):
                upgrade()
            print("✓ Database schema upgraded to latest revision (flask db upgrade)")
    finally:
        # The URL carries the master password; keep it in the config only while Alembic reads it.
        app.config.pop("MIGRATIONS_DATABASE_URI", None)


def _is_local_database(uri):
    """
    True for a database on this machine: SQLite, a Unix socket, localhost or a loopback address. A URL with no
    host part can still name a remote server through its query string (postgresql:///db?host=db.example.com), so
    that host is the one that counts.
    """
    import ipaddress

    from sqlalchemy.engine import make_url

    url = make_url(uri)
    host = url.host or (url.query["host"] if "host" in url.query else None)
    if isinstance(host, tuple):
        host = host[0] if host else None
    if not host:
        return True
    if host.startswith("/") or host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def seed_sample_data(app):
    """
    Seed under the same advisory lock as the schema upgrade. Without it two
    simultaneous initialisers both pass the "no users yet" check and the slower
    one dies on a unique constraint (seen on a real deploy). Under the lock the
    second one waits, then takes the "already has users" skip path.
    """
    from sqlalchemy.exc import IntegrityError

    from ..extensions import db

    with app.app_context():
        with _init_lock(db):
            try:
                _seed_sample_data(app)
            except IntegrityError:
                # Defence in depth: the lock is the fix; if another writer still got
                # in, its rows are the seed, so this run has nothing left to do.
                db.session.rollback()
                print("⏭  Skipping seed: another process seeded the database first")


def _seed_sample_data(app):
    """
    Insert sample data for demo purposes.
    Only runs when:
      - Database has no users yet (empty check)
      - ENV != 'production'  OR  SEED_DB=true is explicitly set

    Passwords come from environment variables — no hardcoded credentials.
    Falls back to demo values only in non-production environments.
    """
    from ..extensions import db
    from ..models.project import Project
    from ..models.task import Task
    from ..models.team import Team
    from ..models.user import User

    env = environment_name()
    force_seed = os.environ.get("SEED_DB", "false").lower() == "true"

    if env == "production" and not force_seed:
        print("⏭  Skipping seed: ENV=production (set SEED_DB=true to override)")
        return

    with app.app_context():
        if User.query.count() > 0:
            print("⏭  Skipping seed: database already has users")
            return

        print("🌱 Seeding sample data...")

        # See Ephemeral-Deploy's docs/design-decisions.md#seeding-fails-closed-outside-local-development
        seed_env_keys = ("SEED_ADMIN_PASSWORD", "SEED_MANAGER_PASSWORD", "SEED_DEV_PASSWORD")
        if env != "development":
            missing = [k for k in seed_env_keys if not os.environ.get(k)]
            if missing:
                raise RuntimeError(
                    "Refusing to seed a deployed database with default credentials. "
                    f"Missing injected seed passwords: {', '.join(missing)}. "
                    "Inject them from your secret store into the environment of this "
                    "task — check that wiring before retrying."
                )

        # The default passwords are public. In development they seed only a local database, or on an explicit opt-in.
        if env == "development" and not all(os.environ.get(k) for k in seed_env_keys):
            if not _is_local_database(app.config["SQLALCHEMY_DATABASE_URI"]) and (
                os.environ.get("ALLOW_DEFAULT_SEED", "").strip().lower() != "true"
            ):
                raise RuntimeError(
                    "Refusing to seed default seed passwords into a non-local database. Set the SEED_*_PASSWORD "
                    "variables, or ALLOW_DEFAULT_SEED=true if this is a throwaway environment."
                )

        admin_password = os.environ.get("SEED_ADMIN_PASSWORD", "ChangeMe-Admin-2024!")
        manager_password = os.environ.get("SEED_MANAGER_PASSWORD", "ChangeMe-Manager-2024!")
        dev_password = os.environ.get("SEED_DEV_PASSWORD", "ChangeMe-Dev-2024!")

        # Teams
        team_eng = Team(name="Engineering", description="Backend and frontend developers")
        team_product = Team(name="Product", description="Product managers and designers")
        db.session.add_all([team_eng, team_product])
        db.session.commit()

        # Users
        admin = User(
            email="admin@nexusdeploy.com", username="admin", full_name="Admin User", role="admin", team_id=team_eng.id
        )
        admin.set_password(admin_password)

        manager = User(
            email="manager@nexusdeploy.com",
            username="manager",
            full_name="Manager User",
            role="manager",
            team_id=team_eng.id,
        )
        manager.set_password(manager_password)

        dev1 = User(
            email="dev1@nexusdeploy.com",
            username="developer1",
            full_name="Developer One",
            role="developer",
            team_id=team_eng.id,
        )
        dev1.set_password(dev_password)

        dev2 = User(
            email="dev2@nexusdeploy.com",
            username="developer2",
            full_name="Developer Two",
            role="developer",
            team_id=team_eng.id,
        )
        dev2.set_password(dev_password)

        db.session.add_all([admin, manager, dev1, dev2])
        db.session.commit()

        # Projects
        project1 = Project(name="NexusDeploy Platform", description="CI/CD automation platform", team_id=team_eng.id)
        project2 = Project(name="Mobile App", description="iOS and Android applications", team_id=team_eng.id)
        db.session.add_all([project1, project2])
        db.session.commit()

        # Tasks
        tasks = [
            Task(
                title="Implement authentication system",
                description="Build JWT-based authentication with refresh tokens",
                priority="high",
                status="in_progress",
                project_id=project1.id,
                creator_id=manager.id,
                assignee_id=dev1.id,
            ),
            Task(
                title="Set up CI/CD pipeline",
                description="Configure GitHub Actions for automated testing and deployment",
                priority="critical",
                status="todo",
                project_id=project1.id,
                creator_id=manager.id,
                assignee_id=dev2.id,
            ),
            Task(
                title="Design user dashboard",
                description="Create mockups for the main user dashboard",
                priority="medium",
                status="done",
                project_id=project2.id,
                creator_id=manager.id,
                assignee_id=dev1.id,
            ),
        ]
        db.session.add_all(tasks)
        db.session.commit()

        print("\n" + "=" * 60)
        print("✓ Sample data seeded successfully")
        print("=" * 60)
        print("\n  Users created: admin, manager, developer1, developer2")
        # Passwords are never logged. In deployed environments they are injected
        # from a secret store; for local docker-compose they are the
        # SEED_*_PASSWORD env vars, or the documented dev defaults if unset.
        print("  Login: POST /api/v1/auth/login")
        print("=" * 60 + "\n")


def ensure_probe_account(app):
    """
    The smoke test's login account: a developer named by SMOKE_USER, with SMOKE_PASSWORD. Idempotent.

    Only an account that is the probe is ever touched: one with this username whose email or role is not the
    probe's (SMOKE_USER=admin would otherwise reset the real admin's password and reactivate it) stops init_db
    with an error. Looked up and created under the initialiser lock, so two initialisers do not both create it.
    """
    username = (os.environ.get("SMOKE_USER") or "").strip().lower()
    password = os.environ.get("SMOKE_PASSWORD") or ""
    if not username and not password:
        return
    if not username:
        raise RuntimeError("SMOKE_PASSWORD is set but SMOKE_USER is not: the probe account needs both")
    if not password:
        raise RuntimeError("SMOKE_USER is set but SMOKE_PASSWORD is not: the probe account needs both")

    from sqlalchemy.exc import IntegrityError

    from ..extensions import db
    from ..models.user import User

    probe_email = f"{username}@probe.invalid"

    def adopt_or_create():
        probe = User.query.filter_by(username=username).first()
        if probe is None:
            probe = User(email=probe_email, username=username, full_name="Smoke probe", role="developer")
            db.session.add(probe)
        elif probe.email != probe_email or probe.role != "developer":
            raise RuntimeError(
                f'SMOKE_USER "{username}" names an existing account that is not the probe account (the probe is a '
                f"developer with the email {probe_email}); choose another SMOKE_USER. Nothing was changed."
            )
        probe.is_active = True
        probe.set_password(password)
        db.session.commit()

    with app.app_context():
        with _init_lock(db):
            try:
                adopt_or_create()
            except IntegrityError:
                # Defence in depth, as in seed_sample_data: another process created it first; take it over.
                db.session.rollback()
                adopt_or_create()


def init_database():
    """Main entry point — runs all init steps in order."""
    from .. import create_app

    env = environment_name()
    print(f'\n{"=" * 60}')
    print(f"  NexusDeploy DB Init  |  ENV={env}")
    print(f'{"=" * 60}\n')

    print("── Step 1/3: App DB user ─────────────────────────────")
    create_app_user()

    print("\n── Step 2/3: Schema ──────────────────────────────────")
    app = create_app(env)
    create_schema(app, master_database_url())

    print("\n── Step 3/3: Sample data ─────────────────────────────")
    seed_sample_data(app)
    ensure_probe_account(app)

    print("\n✅ DB init complete\n")


if __name__ == "__main__":
    init_database()
