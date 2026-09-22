# 0001: Defer multi-tenancy

## Context

The schema has no tenant/organisation concept. Adding one later means touching every query, every unique constraint and every migration that follows, so the usual advice is to decide before the second table lands.

## Decision

Deferred. Revisit at Stage 8, once the trimmed feature set (search, outbox, export, analytics, idempotency keys, OpenAPI) is in place and the shape of the data is settled.

## Consequences

- Every query written before Stage 8 is single-tenant; none of it is tenant-scoped.
- The retrofit at Stage 8 will touch every list/read query, add a `tenant_id` (or equivalent) column and constraint to every tenant-owned table, and needs its own migration and access-control audit.
- This is a deliberate reversal of the initial recommendation (decide now); the cost of retrofitting was accepted in exchange for not designing tenancy against a still-changing feature set.
