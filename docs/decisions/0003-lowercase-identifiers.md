# 0003: Lowercase email and username on write

## Context

Email and username were compared case-sensitively, so `A@x.com` and `a@x.com` could both register, and login was case-sensitive against whatever case the row happened to hold. The standard fixes are a case-insensitive comparison at read time or normalising at write time.

## Decision

Lowercase on write, plus a unique index, delivered as an expand-then-contract migration (D7, migration `e7a3b1c94d05`).

## Consequences

- New rows always store lowercase `email`/`username`; existing rows were backfilled by the migration.
- Lookups (login, registration uniqueness) compare against the stored value directly, with no `LOWER()` wrapping needed at query time.
- An optional follow-up — a database `CHECK (username = lower(username))` constraint — was identified but not added; nothing currently enforces the invariant below the application layer.
