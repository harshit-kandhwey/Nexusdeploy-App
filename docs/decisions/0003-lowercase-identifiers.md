# 0003: Lowercase email and username on write

## Context

Email and username were compared case-sensitively, so `A@x.com` and `a@x.com` could both register, and login was case-sensitive against whatever case the row happened to hold. The standard fixes are a case-insensitive comparison at read time or normalising at write time.

## Decision

Lowercase on write, plus a unique index, delivered as an expand-then-contract migration (D7, migration `e7a3b1c94d05`).

## Consequences

- New rows always store lowercase `email`/`username`; existing rows were backfilled by the migration.
- Lookups (login, registration uniqueness) compare `db.func.lower(column)` against the lowercased input, so they do not depend on the backfill having run. The functional index on `lower(...)` is what keeps them fast.
- The follow-up the first version of this record left open is done (migration `d8a1f3c5b7e2`): `CHECK (username = lower(username))` and `CHECK (email = lower(email))` on PostgreSQL, and a unique index on `lower(name)` for teams, so the invariant now holds below the application layer. The migration lowercases any stray row first and stops, naming ids, if two team names differ only by case.
