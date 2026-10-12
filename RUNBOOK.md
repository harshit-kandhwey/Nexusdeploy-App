# Runbook

Operational procedures for this app. For the full contract (env vars, health endpoints, probes, migrations, deployment recipes) see [docs/INTEGRATION.md](docs/INTEGRATION.md); this file is the shorter "what do I do right now" companion.

## Backup and restore

The app has no backup tooling of its own — Postgres is the source of truth, and standard `pg_dump`/`pg_restore` cover it. What matters here is a documented, **tested** procedure, not new code.

### Backup

```bash
pg_dump -h <host> -U <app_or_admin_role> -d <database> -F c -f backup.dump
```

`-F c` (custom format) is required for `pg_restore` below — a plain-SQL dump (`-F p`) works too but loses the parallel-restore and selective-restore options. Take this from a role with read access to every table; the app's own least-privilege role (`src/init_db.py`) is sufficient. Store `backup.dump` somewhere durable and access-controlled outside this repo — it contains user emails and password hashes.

### Restore

```bash
# Stop the API, workers and beat first: they would reconnect as soon as the sessions below are terminated.
# Postgres 15 refuses DROP DATABASE while any client is connected, so disconnect them first.
psql -h <host> -U <admin_role> -d postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '<database>' AND pid <> pg_backend_pid();"
psql -h <host> -U <admin_role> -d postgres -c "DROP DATABASE <database>;"
psql -h <host> -U <admin_role> -d postgres -c "CREATE DATABASE <database>;"
pg_restore -h <host> -U <admin_role> -d <database> backup.dump
```

Needs an admin-level role (not the app's own least-privilege one) to drop/create the database. After restoring, confirm the app can actually read it — a restore that completes without error but leaves data the app's own models reject is not a successful restore. Use the `development` config with `DATABASE_URL` pointed at the restored database: `create_app('testing')` refuses any database that is not on a local host or whose name does not start or end with `test`, so it cannot check a real production-named restore.

```bash
DATABASE_URL=postgresql://... ENV=development python -c "
from src.app import create_app
from src.models.user import User
app = create_app('development')
with app.app_context():
    print(User.query.count())
"
```

A restored database is missing whatever changed between the backup and the incident — there is no point-in-time recovery here unless the Postgres host itself provides WAL archiving, which is an infrastructure concern (Ephemeral-Deploy/Kubeforge), not this repo's.

### Drill log

| Date | Who/what | Result |
| --- | --- | --- |
| 2026-09-28 | Full drill in a throwaway `postgres:15-alpine` container: seeded a team and a user, `pg_dump -F c`, inserted a second team (to prove the restore reverts to the backup point, not current state), dropped and recreated the database, `pg_restore`, then confirmed via `psql` that only the pre-backup team existed and via the app's own `User` model that the restored user's password hash still verified correctly. | Passed. Restore reverted exactly to the backup point; the app read the restored data with no schema or integrity issues. |

The 2026-09-28 entry verified the restore against a `test`-named database, so it did not exercise the production-named path above; re-run the drill with a production-style database name before relying on it. Re-run this drill whenever the schema changes meaningfully (a new required column, a new table with a foreign key that must round-trip) or at least once before the first real production restore is ever needed for real.

## Schema changes and downgrades

Migrations run as the master user through `python -m src.init_db` (the master user owns the tables; the app role cannot alter them). They are forward-only in practice: the downgrade of the first migrations drops tables and their data, and some upgrades cannot be undone (`e7a3b1c94d05` lowercases identifiers for good). **Do not run `flask db downgrade` on a database that holds data.** To go back, restore the pre-upgrade backup (above) and deploy the previous image; take that backup before every release that carries a migration. If `init_db` stops with `DB_MASTER_USER cannot take ownership`, the master user is neither a superuser nor a member of the app role: use a role that is (or run `ALTER TABLE ... OWNER TO <master>` for each table the message names) and run it again. `init_db` also runs `REVOKE CREATE ON SCHEMA public FROM PUBLIC`, which is database-wide (every role that relied on `PUBLIC`, not only the app role) and a no-op on PostgreSQL 15 and later, where `PUBLIC` no longer has `CREATE`; the app expects a dedicated database. A role that needs to create objects in `public` gets `GRANT CREATE ON SCHEMA public TO <role>`.

## Common incidents

Each of these is documented in more depth in `docs/INTEGRATION.md`; this is the quick-reference version.

**App won't start / fails readiness.** Check `/health` (DB + Redis) and `/ready` (also checks the migration head) — the response body says which dependency failed. A `SQLALCHEMY_DATABASE_URI missing` error at startup means a required env var wasn't injected; production fails fast and lists every missing one at once.

**Worker isn't processing tasks.** Confirm the worker actually registered the tasks it should (`celery -A src.celery_worker:celery inspect registered`) — a task the API dispatches but the worker never imported is silently discarded (this bit the project once, D19; the fix was adding `src.tasks.email_tasks` etc. to Celery's `imports` list, so a new task module needs the same).

**Redis is down.** Auth fails closed (every JWT request is rejected) by design; rate limiting and login lockout fail open (skipped, logged) rather than blocking legitimate traffic. This is intentional, not a bug to "fix" under pressure — see `docs/INTEGRATION.md`'s notes on each.

**Migration won't apply / seems stuck.** Migrations run under a Postgres advisory lock (`src/init_db.py`); a second initializer starting at the same time waits rather than racing, and is expected to finish quickly once the first one does. If it's genuinely stuck, check for a lock held by a crashed process (`SELECT * FROM pg_locks WHERE locktype = 'advisory';`) rather than killing anything blind.

**A user is locked out of login.** Expected after `LOGIN_LOCKOUT_THRESHOLD` (default 5) consecutive failures; the lock backs off automatically (60s, doubling, up to 900s) and clears on a successful login. Do not manually clear Redis state for this — it is designed to self-heal, and clearing it defeats the point of the lockout for an attacker still trying.

**Files left in object storage after deletes.** When storage refuses a delete, the object key goes into the `pending_deletions` table and the beat job `retry-pending-deletions` retries it every 15 minutes (the delay between tries grows to 12 hours). A row with 12 attempts is given up on: the log says `pending deletion "<key>" ... gave up` on every run. Fix the storage problem and remove the object by hand, then `DELETE FROM pending_deletions WHERE storage_key = '<key>'` (or reset `attempts` to 0 to let beat retry it).

**Queue depth growing / autoscaling not keeping up.** Queue-depth Prometheus gauges are on `/metrics` (K4) — check those against the configured KEDA trigger (Kubeforge) or ECS scaling policy (Ephemeral-Deploy) before assuming an app-side problem.
