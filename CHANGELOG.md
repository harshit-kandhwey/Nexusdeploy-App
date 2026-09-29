# Changelog

All notable changes to this project are documented in this file. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning follows [Semantic Versioning](https://semver.org/) once a version past `0.1.0` is tagged (see [Versioning](#versioning) below).

## [Unreleased]

Everything below has landed on `main` since `v0.1.0` and is not yet tagged.

### Added

- Full-text/substring search across tasks and projects (`GET /search`).
- One outbound webhook on task assignment, HMAC-signed, retried with backoff, dead-lettered on permanent failure.
- Task export (CSV/JSON) and CSV import with row-level error reporting.
- Task depth: labels, single-level subtasks, a status workflow (enforced transitions, not an arbitrary jump), time tracking, team archive, an activity feed from the audit log (including comments and attachments), watchers, and `@mention` notifications in comments.
- Analytics per team: workload, cycle time, and a burndown series — all cached and refreshed on a schedule, with a live fallback on a cache miss.
- Idempotency keys on `POST /tasks` and `POST /projects`; weak `ETag`/`If-Match` on task and project reads/updates; scoped, revocable API keys (`X-Api-Key`, read-only) on two routes.
- A uniform `error` field on every error response, including flask-jwt-extended's own JWT-failure responses (which keep their original `msg` field too, for compatibility).
- Opt-in cursor pagination (`?cursor=`) on every list endpoint, alongside the existing `page`/`per_page`.
- A `schemathesis` CI job that fuzzes the app against its own OpenAPI spec (report-only for now — see `docs/TODO.md`'s G7 entry for the two systemic spec-accuracy gaps it found).
- Structured JSON logs with request/trace IDs; queue-depth metrics for autoscaling; OTel span linkage across Flask, Celery, SQLAlchemy and Redis.
- `<NAME>_FILE` secret resolution; configurable `DB_SSLMODE`; read-only-root-filesystem support, verified by running the built images `--read-only`.
- A Locust load-test harness and a seed/demo-data CLI (`loadtest/`).
- Password reset and email verification; refresh-token rotation with reuse detection; login lockout with backoff; per-user and per-IP rate limits.
- Attachments (upload/list/download/delete) with virus scanning; email/in-app notifications with per-event opt-out; a beat schedule for due-soon/overdue digests, notification retention, and stuck-scan re-queueing.
- Circuit breakers on external calls (SMTP email, S3 storage, the outbound webhook): after `CIRCUIT_BREAKER_FAILURE_THRESHOLD` consecutive failures, further calls fail fast for `CIRCUIT_BREAKER_OPEN_SECONDS` instead of each paying a full connect/read timeout.
- JWT signing-key rotation: every token now carries a `kid` header; `JWT_RETIRED_SIGNING_KEYS` verifies tokens signed under a retired key without forcing every session to re-login, unlike rotating `SECRET_KEY`.
- GDPR data export (`GET /users/{id}/export`) and account erasure (`POST /users/{id}/erase`, anonymises without deleting the user's created content).
- `CODEOWNERS`, `SECURITY.md` and a tested backup/restore drill in `RUNBOOK.md`.

### Changed

- Restructured `src/` into its documented target layout; split adapters (storage, email, scan) behind provider-neutral interfaces chosen by env var.
- Moved to Python 3.13 (distroless has no 3.12).
- Case-insensitive, lowercase-on-write identifiers (usernames, emails).

### Fixed

- A wide set of defects found during the initial full-repo review — see `docs/RESTRUCTURE-PLAN.md` (local, not committed) and the `D`-numbered items in `docs/TODO.md` (also local) for the complete list: trusted-proxy handling, health-check semantics, migrations moved out of worker start, placeholder-secret rejection, request-ID propagation, a last-admin lockout guard, constant-time login, refresh-token rotation, and more.

## [0.1.0] - 2026-09-20

Initial tagged baseline: the Flask project-management API extracted from Ephemeral-Deploy's `app/`, with CI (tests on Postgres, image builds) and pre-commit hooks green.

## Versioning

No version past `0.1.0` has been tagged yet. Once one is, this project follows Semantic Versioning against the HTTP API contract documented in `docs/INTEGRATION.md`: a breaking change to an existing endpoint, response shape, or the container contract is a major version bump; an additive, backward-compatible change (a new endpoint, a new optional field) is a minor bump; a fix with no contract change is a patch.
