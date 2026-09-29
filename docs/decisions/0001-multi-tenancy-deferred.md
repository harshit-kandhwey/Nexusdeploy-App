# 0001: Defer multi-tenancy

## Context

The schema has no tenant/organisation concept. Adding one later means touching every query, every unique constraint and every migration that follows, so the usual advice is to decide before the second table lands.

## Decision

Deferred. Revisit at Stage 8, once the trimmed feature set (search, outbox, export, analytics, idempotency keys, OpenAPI) is in place and the shape of the data is settled.

## Consequences

- Every query written before Stage 8 is single-tenant; none of it is tenant-scoped.
- The retrofit at Stage 8 will touch every list/read query, add a `tenant_id` (or equivalent) column and constraint to every tenant-owned table, and needs its own migration and access-control audit.
- This is a deliberate reversal of the initial recommendation (decide now); the cost of retrofitting was accepted in exchange for not designing tenancy against a still-changing feature set.

## Update (2026-09-29)

Stage 8 (G1-G7: labels, watchers, subtasks, time tracking, @mentions, analytics, API keys, the error envelope, cursor pagination) landed and closed without multi-tenancy being part of its scope — the backlog items picked afterward (JWT key rotation, GDPR export/erasure, circuit breakers) didn't touch it either. The trigger this ADR named ("once Stage 8 ... is in place") has now occurred without the revisit happening. This is not a decision to stay deferred indefinitely by default: it is an open item that needs its own explicit choice, the same way the original deferral was an explicit choice rather than an oversight.
