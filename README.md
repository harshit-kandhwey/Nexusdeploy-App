# Nexusdeploy App

A project-management REST API (teams, projects, tasks, comments, role-based access, audit log) with asynchronous background workers. Built to be a **realistic, production-style workload** that is portable across clouds, on-prem and local machines, and shipped as container images that any platform can run. Deployment infrastructure lives in other repos; see [Repository boundaries](#repository-boundaries).

> **Status:** the API, workers, migrations, container images and the portability adapters (storage, email, malware scan) are working today, along with attachments, notifications, scheduled jobs, password reset and email verification, search, webhooks and analytics. This README marks what is **current** versus **planned**.

## Contents

- [What it does](#what-it-does)
- [Architecture](#architecture)
- [Repository boundaries](#repository-boundaries)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [API overview](#api-overview)
- [Development](#development)
- [Using the images](#using-the-images)
- [Documentation](#documentation)
- [Roadmap](#roadmap)

## What it does

| Capability | Status |
| --- | --- |
| Register, login, refresh, logout with JWT and server-side revocation | Current |
| Users, teams, projects, tasks, comments | Current |
| Roles (`admin`, `manager`, `developer`) enforced per endpoint | Current |
| Audit log of every mutation and failed login | Current |
| Redis-backed rate limiting (per IP when anonymous, per user when signed in), token revocation and session state | Current |
| Session security: single-use refresh tokens with reuse detection, login lockout with backoff, sessions ended on password change | Current |
| Password reset and email verification by emailed, signed tokens | Current |
| Request validation with schemas, request IDs, dependency-aware `/ready` | Current |
| Celery workers, per-slot queues | Current |
| Notifications: in-app (list, mark read) and email (assignment, comment), per-user opt-out, via a pluggable email adapter (console or SMTP) | Current |
| Prometheus metrics (including Celery queue depth), OpenTelemetry tracing (including into Celery tasks), Swagger UI | Current |
| Alembic migrations with concurrency-safe upgrade and seeding | Current |
| Task attachments: upload, download, delete; size and MIME allow-list; malware scan before download, via a pluggable adapter (local disk or S3-compatible storage; no-op or ClamAV scanning) | Current |
| Scheduled jobs: due-soon and overdue digests, notification retention purge, a self-healing re-queue for a stuck attachment scan | Current |
| Search across tasks and projects, ranked full-text on PostgreSQL | Current |
| Idempotency-Key on task and project creation, safe to retry | Current |
| Outbound webhook on task assignment, HMAC-signed, off by default (`WEBHOOK_URL`) | Current |
| Task export (CSV/JSON) and CSV import with row-level errors | Current |
| Workload analytics per team, cached and refreshed by beat | Current |
| Project activity feed from the audit log | Current |
| ETag/If-Match on task, project, team, user and time-entry updates, and time-entry deletes (optimistic concurrency) | Current |
| Scoped, revocable API keys (`X-Api-Key`): `read` (search, task export) or `write` (also create/update tasks, create comments and time entries; never delete) | Current |
| Cycle-time analytics per team (count, average, median hours to done), cached and refreshed by beat | Current |
| Team archive (`PUT /teams/{id} {"status": "archived"}`), matching the existing project archive | Current |
| Task labels: free-form, deduplicated, up to 20 per task, on create and update | Current |
| Task watchers: watch/unwatch, notified of comments alongside the assignee | Current |
| Single-level subtasks (`parent_task_id`), status workflow transitions, time tracking (`time_entries`), @mentions in comments | Current |
| Burndown analytics per team, cached and refreshed by beat | Current |
| Uniform error envelope: every error response carries an `error` key (JWT auth errors keep `msg` too, for compatibility) | Current |
| Cursor pagination (`?cursor=`) on tasks, projects, teams, users and notifications, opt-in alongside the existing `page`/`per_page` | Current |
| Schemathesis fuzzing the OpenAPI spec in CI (blocking) | Current |
| JWT signing-key rotation (`kid`-tagged tokens, `JWT_RETIRED_SIGNING_KEYS`), no forced logout | Current |
| GDPR data export (`GET /users/{id}/export`) and erasure (`POST /users/{id}/erase`, anonymises without deleting content) | Current |
| Circuit breakers on external calls (SMTP, S3, outbound webhook): fail fast, without attempting the call, after repeated failures | Current |
| ETag/If-Match on other resources, OpenAPI generated from marshmallow schemas | Planned |
| Proxy-aware config (trusted hop count, `TRUSTED_PROXY_COUNT`) | Current |
| Deployment infrastructure (Terraform, Helm chart, GitOps, ECS) | Not in this repo; see [Repository boundaries](#repository-boundaries) |
| `docker-compose.yml` for local development | Current: an `init` service creates the schema and seeds demo users, then the api, worker and beat start |

## Architecture

```
            clients
               │  HTTPS
        ┌──────▼───────┐
        │ Ingress / LB │  terminates TLS
        └──────┬───────┘
               │ HTTP :5000
        ┌──────▼───────┐        ┌───────────┐
        │  api (Flask, │───────▶│ PostgreSQL│
        │  gunicorn)   │        └───────────┘
        └──┬────────┬──┘        ┌───────────┐
           │        └──────────▶│   Redis   │  JWT blocklist · sessions ·
           │ enqueue            └─────▲─────┘  lockout · rate limits · Celery broker
        ┌──▼───────┐                  │
        │  worker  │──────────────────┘
        │ (Celery) │
        └──────────┘   ┌────────┐
        ┌──────────┐   │  beat  │  singleton scheduler
        │ init job │   └────────┘
        └──────────┘  one-shot: DB role, migrations, seed
```

One codebase, three long-running roles (`api`, `worker`, `beat`) and one-shot operations tasks. See [docs/INTEGRATION.md](docs/INTEGRATION.md) for the full contract.

**Repository layout (current)**

```
src/
  app.py            application factory, health, metrics
  runtime/          /live and /ready checks, X-Request-ID, logging, tracing
  config/           environment-driven configuration, including file-mounted secrets
  extensions.py     Flask/Celery/Redis extension objects
  api/v1/           auth, users, teams, projects, tasks, comments, attachments, notifications, search, task_export, task_watchers, time_entries, activity, analytics, api_keys
  schemas/          request-body schemas
  models/           SQLAlchemy models
  adapters/         storage (local, S3), email (console, SMTP) and malware-scan (none, ClamAV) backends
  services/         sessions, login lockout, account tokens, notifications, cache, search, idempotency, api keys, mentions, analytics, circuit breaker
  tasks/            Celery tasks: email, webhook delivery, attachment scan, scheduled jobs
  utils/            validation, pagination, decorators
  cli/              one-shot tasks: init_db (DB role + migrations + seed), smoke_test, queue_depth_check, seed_demo (dev/test-only demo data)
  init_db.py, smoke_test.py, queue_depth_check.py   shims, so `-m src.<name>` keeps working
migrations/         Alembic
tests/              pytest suite, by area: api/ auth/ schemas/ tasks/ adapters/ database/ runtime/
Dockerfile          api image
Dockerfile.worker   worker/beat image
gunicorn.conf.py    API server settings (from the environment)
docs/               integration contract, decision records (docs/decisions/)
```

## Repository boundaries

Three related repos, one owner each:

| Repo | Owns |
| --- | --- |
| **Nexusdeploy-App** (this repo) | All application code: the Flask API, Celery worker and beat, migrations, the Dockerfile, the image build, and the workload contract (entrypoints, `/health`, `/live`, `/ready`, `/metrics`, env vars, one-shot tasks such as `src.init_db`, `src.smoke_test`, `src.queue_depth_check`) |
| [Ephemeral-Deploy](https://github.com/harshit-kandhwey/Ephemeral-Deploy) | The AWS ECS infrastructure code (Terraform, blue-green, CI/CD, monitoring) that deploys this workload |
| [Kubeforge](https://github.com/harshit-kandhwey/Kubeforge) | The Kubernetes infrastructure code (Terraform, Helm chart, GitOps, cluster config) that deploys this workload |

Infra repos consume this repo only as container images and the documented contract ([docs/INTEGRATION.md](docs/INTEGRATION.md)); they never edit its code. This repo contains no infrastructure or deployment code for any deployed target (ECS, Kubernetes). A local-development compose file is the one exception.

## Quick start

Requires Python 3.13 (the version the images and CI use), PostgreSQL (or SQLite for a quick look) and Redis.

```bash
pip install --require-hashes -r requirements-build.txt   # hashed build backends (and pip) for the sdist-only packages
pip install --require-hashes --no-build-isolation -r requirements.txt

# Redis on localhost:6379 is required (rate limiting, JWT revocation, cache, Celery).
export ENV=development
python -m src.init_db          # creates the schema and seeds demo users (development only)
ENV=development python -m src.run   # dev server on http://127.0.0.1:5000 (loopback only)
```

Then:

```bash
curl -s localhost:5000/health
curl -s -X POST localhost:5000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"<SEED_ADMIN_PASSWORD>"}'
```

Seeded demo users (development only): `admin`, `manager`, `developer1`, `developer2`. Set `SEED_ADMIN_PASSWORD`, `SEED_MANAGER_PASSWORD` and `SEED_DEV_PASSWORD` before `init_db` and use those to log in. Without them, a development seed falls back to built-in defaults (see `init_db.py`), and only on a local database or with `ALLOW_DEFAULT_SEED=true`; those defaults are public and **must not** be used elsewhere. In any non-development environment, seeding refuses to run without `SEED_*_PASSWORD` set.

Swagger UI is at `/apidocs` when `ENABLE_SWAGGER=true` (default in development, off in production).

To run a worker locally:

```bash
celery -A src.celery_worker:celery worker --loglevel=info
```

Copy `.env.example` to `.env` first (it is git-ignored): the compose file reads its secrets from it (`POSTGRES_PASSWORD`, `SECRET_KEY`, `JWT_SECRET_KEY`, `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD` and the three `SEED_*_PASSWORD` of the demo users; sign in as `admin` with `SEED_ADMIN_PASSWORD`) and stops with a message when one is missing. Use only letters and digits in `POSTGRES_PASSWORD`: the compose file puts it into `DATABASE_URL` by string interpolation, so a password containing `@`, `/`, `:`, `%`, `#` or `?` breaks the URL (`%41` even decodes silently to `A`); `openssl rand -hex 16` makes a safe one. Every published port is bound to `127.0.0.1`. `docker compose up` then brings up the whole stack from `docker-compose.yml` (Postgres, Redis, MinIO, MailHog, init, api, worker, beat, redis-commander): a one-shot `init` service creates the schema and seeds the demo users, and the api, worker and beat wait for it and for MinIO/MailHog. The source is not mounted, so rebuild after a code change (`docker compose up --build`). See [loadtest/README.md](loadtest/README.md) for seeding a realistic dataset and running a load test against the stack.

## Configuration

Everything is an environment variable. Production fails fast at startup and lists every missing required variable.

| Variable | Required | Purpose |
| --- | --- | --- |
| `ENV` | No | `development` \| `production` \| `testing`; unset means `production` |
| `DATABASE_URL` | Production | PostgreSQL connection string |
| `SECRET_KEY` | Production | Flask secret, 32+ random characters (12+ distinct, no repeating block); placeholders and predictable values are rejected in production |
| `JWT_SECRET_KEY` | Production | JWT signing key; must differ from `SECRET_KEY` in production (no fallback there) |
| `REDIS_URL` | Production | Token blocklist, sessions, login lockout (default `redis://localhost:6379/0` outside production) |
| `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` | Production | Celery (default local Redis outside production) |
| `CELERY_TASK_QUEUE` | No | Queue name for this deployment or slot |
| `CORS_ORIGINS` | No | Comma-separated allowed browser origins |
| `TRUSTED_PROXY_COUNT` | No | Reverse proxies whose forwarded headers are trusted (default `0`) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | No | Enables tracing |
| `LOG_LEVEL`, `LOG_FORMAT` | No | `INFO` by default; `text` (default) or `json` log lines |
| `DB_SSLMODE` | No | TLS mode of `init_db`'s privileged connection (default `require`; `disable` for a database without TLS) |
| `<NAME>_FILE` | No | Read a secret from a file instead of the environment (Kubernetes or Docker secret mounts); the supported names are under [Secrets](docs/INTEGRATION.md#secrets) |

The complete reference, including database-init and seed variables, is in [docs/INTEGRATION.md](docs/INTEGRATION.md#3-configuration-environment-variables).

## API overview

Base path `/api/v1`, JSON, `Authorization: Bearer <token>`.

| Area | Endpoints |
| --- | --- |
| Auth | `POST /auth/register` · `register/confirm` · `login` · `refresh` · `logout` · `GET /auth/me` · `POST /auth/password-reset/request` · `confirm` · `POST /auth/verify-email/request` · `confirm` |
| Search | `GET /search?q=` (tasks and projects, scoped to your team) |
| Export/Import | `GET /tasks/export` (CSV/JSON) · `POST /tasks/import` (CSV, row-level errors) |
| Analytics | `GET /analytics/workload` · `cycle-time` · `burndown` (`?team_id=`, staff only, cached) |
| Activity | `GET /projects/{id}/activity` (audit log, project + its tasks) |
| API keys | `POST/GET /api-keys` · `DELETE /api-keys/{id}` (create, list your own, revoke) |
| Users | `GET /users` · `GET/PUT/DELETE /users/{id}` · `GET /users/{id}/export` · `POST /users/{id}/erase` |
| Teams | `GET/POST /teams` · `GET/PUT /teams/{id}` |
| Projects | `GET/POST /projects` · `GET/PUT /projects/{id}` |
| Tasks | `GET/POST /tasks` · `GET/PUT/DELETE /tasks/{id}` · `GET /tasks/{id}/subtasks` |
| Comments | `GET/POST /tasks/{id}/comments` (`@username` notifies a same-team member) |
| Attachments | `GET/POST /tasks/{id}/attachments` · `GET /attachments/{id}/download` · `DELETE /attachments/{id}` |
| Watchers | `GET /tasks/{id}/watchers` · `POST/DELETE /tasks/{id}/watch` |
| Time entries | `GET/POST /tasks/{id}/time-entries` · `PUT/DELETE /time-entries/{id}` |
| Notifications | `GET /notifications` · `PUT /notifications/{id}/read` |

Operational endpoints: `GET /health`, `/live`, `/ready`, `/metrics`.

## Development

```bash
# tests: in-memory SQLite (or TEST_DATABASE_URL, a local Postgres database whose name starts or ends with `test`), and Redis on localhost:6379 (DB 15)
pip install --require-hashes -r requirements-build.txt
pip install --require-hashes --no-build-isolation -r requirements-dev.txt   # adds pytest; the images never install it
pytest tests/ -v --cov=src --cov-report=term-missing --cov-fail-under=85

# a single test
pytest tests/auth/test_auth.py::test_login_success -v

# lint and static analysis (same as CI)
flake8 . --max-line-length=120 --exclude=migrations/
black --check . && isort --check .
bandit -r src/ -ll
```

Schema changes: edit the model, then create and review a migration.

```bash
flask db migrate -m "describe the change"
```

Migrations must be backwards compatible with the previous release (expand, then contract), because rolling and blue/green deployments run two versions at once.

## Using the images

The app is consumed **as container images**; it contains no cloud-specific code.

- `Dockerfile`: API (gunicorn on `:5000`).
- `Dockerfile.worker`: Celery worker and beat.
- Distroless, non-root (uid 65532). No shell: command overrides start with `-m <module>` or a script path, never `python`.

Before first start and on every release, run the one-shot initialiser:

```bash
python -m src.init_db     # in a container: override the command to  -m src.init_db
```

For probes, ingress and proxy settings, scaling, blue/green, and what an orchestrator must supply, read **[docs/INTEGRATION.md](docs/INTEGRATION.md)**. That document is written for the people and repositories that deploy this app.

Deploying them is the job of the infrastructure repos listed under [Repository boundaries](#repository-boundaries); any other infrastructure repo should consume the same contract.

## Documentation

| Document | Audience | Contents |
| --- | --- | --- |
| [docs/INTEGRATION.md](docs/INTEGRATION.md) | Infra / platform engineers | Roles, dependencies, env vars, endpoints, probes, images, migrations, scaling, security |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Contributors | Setup, hooks, tests, dependency policy |
| [docs/decisions/](docs/decisions/) | Maintainers and consumers | One record per design decision (context, decision, consequences) |
| [CHANGELOG.md](CHANGELOG.md) | Everyone | What changed, release by release |
| [SECURITY.md](SECURITY.md) | Everyone | How to report a vulnerability, and this repo's security scope |
| [RUNBOOK.md](RUNBOOK.md) | Operators | Backup/restore (tested), common incidents |

## Roadmap

Phase 0 (portability: proxy awareness, liveness/readiness split, graceful shutdown, JSON logs, secret files) and Phase 1 (attachments, notifications, scheduled jobs, password reset, email verification) are done. Search, webhooks, analytics, task depth (labels/subtasks/watchers/time tracking/@mentions), a uniform error envelope, cursor pagination, JWT signing-key rotation, GDPR export/erasure and circuit breakers on external calls have all since landed too.

Deliberately deferred, pending a precondition each:

- Multi-arch images, SBOM and image signing — blocked until a consumer repo (Ephemeral-Deploy or Kubeforge) actually deploys the image.
- OIDC/SSO login — no identity provider chosen yet.
- Azure Blob Storage / GCS storage adapters — no real cloud credentials available to verify either one against a real backend (unit tests against mocks alone were judged insufficient for this repo).
- Real-time updates (e.g. server-sent events), GitHub/Slack integrations, Postgres row-level security — not yet scoped.

**Multi-tenancy is closed, out of scope by design** ([ADR 0001](docs/decisions/0001-multi-tenancy-deferred.md)): the app stays single-tenant, with isolation between organisations achieved at the deployment level (one instance per org), not inside one shared deployment.
