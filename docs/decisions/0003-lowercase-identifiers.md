# 0003: Lowercase email and username on write

## Context

Email and username were compared case-sensitively, so `A@x.com` and `a@x.com` could both register, and login was case-sensitive against whatever case the row happened to hold. The standard fixes are a case-insensitive comparison at read time or normalising at write time.

## Decision

Lowercase on write, plus a unique index, delivered as an expand-then-contract migration (D7, migration `e7a3b1c94d05`).

## Consequences

- New rows always store lowercase `email`/`username`; existing rows were backfilled by the migration.
- Lookups (login, registration uniqueness) compare `db.func.lower(column)` against the lowercased input, so they do not depend on the backfill having run. The functional index on `lower(...)` is what keeps them fast.
- An optional follow-up — a database `CHECK (username = lower(username))` constraint — was identified but not added; nothing currently enforces the invariant below the application layer.
