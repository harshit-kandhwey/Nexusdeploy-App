# 0001: Defer multi-tenancy

**Status:** Closed, 2026-09-29 — out of scope by design. See "Resolution" below; the sections above it are the historical record of the original deferral and its overdue revisit.

## Context

The schema has no tenant/organisation concept. Adding one later means touching every query, every unique constraint and every migration that follows, so the usual advice is to decide before the second table lands.

## Decision

Deferred. Revisit at Stage 8, once the trimmed feature set (search, outbox, export, analytics, idempotency keys, OpenAPI) is in place and the shape of the data is settled.

## Consequences

- Every query written before Stage 8 is single-tenant; none of it is tenant-scoped.
- The retrofit at Stage 8 will touch every list/read query, add a `tenant_id` (or equivalent) column and constraint to every tenant-owned table, and needs its own migration and access-control audit.
- This is a deliberate reversal of the initial recommendation (decide now); the cost of retrofitting was accepted in exchange for not designing tenancy against a still-changing feature set.

## Revisit (2026-09-29)

Stage 8 (G1-G7: labels, watchers, subtasks, time tracking, @mentions, analytics, API keys, the error envelope, cursor pagination) landed and closed without multi-tenancy being part of its scope — the backlog items picked afterward (JWT key rotation, GDPR export/erasure, circuit breakers) didn't touch it either. The trigger this ADR named ("once Stage 8 ... is in place") has now occurred without the revisit happening. This is not a decision to stay deferred indefinitely by default: it is an open item that needs its own explicit choice, the same way the original deferral was an explicit choice rather than an oversight.

## Resolution (2026-09-29)

**Out of scope by design.** The app stays single-tenant. Isolation between separate customers/organisations, if it's ever needed, is achieved at the deployment level — one Nexusdeploy-App instance (its own database, its own Redis) per organisation — not by adding a logical tenant layer inside one shared deployment. `Team` remains the only scoping boundary, and `admin` continues to see across every team within a deployment, as it does today.

Why: a real retrofit isn't a schema tweak. `admin` bypasses team scoping at roughly a dozen call sites across `users.py`, `teams.py`, `tasks.py` and elsewhere; `Team.name` is globally unique; adding a tenant layer above `Team` means touching every one of those checks, every unique constraint, every list/read query, and inventing a cross-tenant "super-admin" concept that doesn't exist today. That is a multi-session rewrite, not an incremental feature, and nothing in this app's actual usage (see "Repository boundaries" in `CLAUDE.md`/`README.md` — this is one workload deployed per infra repo, not a shared SaaS platform serving multiple external customers from one deployment) calls for paying that cost.

This closes the item. It is not expected to be revisited unless a concrete future requirement appears (for example, an actual second customer that must share one deployment) — at which point a new ADR should record that requirement and re-open the design from there, rather than reopening this one.
