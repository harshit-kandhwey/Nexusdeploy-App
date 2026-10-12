# 0008: Migrations run as the master database user

## Context

The app role used to run the Alembic migrations, so it needed `CREATE` on schema `public` and owned every table. A compromised app connection could therefore create functions and tables and drop its own tables. The module docstring of `init_db` recorded the trade-off and named the alternative: run the migrations as the master user and withdraw `CREATE`.

## Decision

`init_db` runs the migrations as `DB_MASTER_USER` whenever `DB_APP_USER` is set. The master user owns the tables; the app role has `USAGE` on the schema, `SELECT`, `INSERT`, `UPDATE` and `DELETE` on the tables and `USAGE`, `SELECT` on the sequences (through grants and default privileges), and `CREATE` is revoked from it and from `PUBLIC`. Tables an earlier deployment created as the app role are handed to the master user once. With no `DB_APP_USER` (local development) there is one database user and the migrations run on the app's own connection.

## Consequences

- The init task (and any worker that runs `init_db` on start) needs `DB_MASTER_USER` and `DB_MASTER_PASSWORD` every time, not only the first time. Long-running pods that set `SKIP_INIT_DB=true` still never see them.
- A non-superuser master must be a member of the app role for the one-time hand-over; otherwise `init_db` stops and names the table.
- The app role can no longer change the schema, so a bug or an injection in the app cannot drop or alter a table.
- `REVOKE CREATE ON SCHEMA public FROM PUBLIC` is database-wide: it removes `CREATE` from every role that relied on `PUBLIC` for it, not only the app role. The app expects a dedicated database. On PostgreSQL 15 and later `PUBLIC` no longer has `CREATE` by default, so the statement changes nothing there. Another role that needs `CREATE` on the schema gets it explicitly: `GRANT CREATE ON SCHEMA public TO <role>`.
- Statements that create the role no longer carry the clear-text password: it is set with a pre-hashed `ALTER ROLE`.
