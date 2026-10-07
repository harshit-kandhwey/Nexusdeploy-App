# Integration Guide (for infrastructure / platform repos)

This document is the contract between Nexusdeploy App and whatever deploys it: Terraform, Helm, Kubernetes manifests, ECS task definitions, Nomad, docker-compose, or a plain VM. It describes **what the app needs from its environment** and **what it exposes**. It contains no cloud-specific instructions on purpose. Kubernetes deployment (Helm chart, GitOps, cluster config) is owned by [Kubeforge](https://github.com/harshit-kandhwey/Kubeforge); this repo contains no chart, manifests or `deploy/` directory.

Status legend: **Current** = true of the code today. **Planned** = intended, and not implemented in this repo yet. Do not build against **Planned** items until they are marked Current.

If you change anything in this document, change the app and the consuming repo together.

---

## 1. Runtime roles

One codebase, three roles. Each is a separate process/container from the same source.

| Role | Purpose | Scaling | Image |
| --- | --- | --- | --- |
| **api** | Flask API served by gunicorn on port `5000` | Horizontal, stateless | `Dockerfile` |
| **worker** | Celery worker consuming `CELERY_TASK_QUEUE` | Horizontal | `Dockerfile.worker` |
| **beat** | Celery beat scheduler | **Exactly one replica** (singleton) | `Dockerfile.worker` |

Beat must never run with more than one replica: duplicate schedulers enqueue duplicate jobs. Use a `Recreate`/stop-before-start rollout, not a rolling one.

## 2. Dependencies the app needs

| Dependency | Required | Notes |
| --- | --- | --- |
| PostgreSQL ≥ 13 | Yes (production) | SQLite is used only for tests and local dev. |
| Redis ≥ 6 | Yes | Used for: JWT revocation list, rate-limit storage, cache, and (by default) the Celery broker and result backend. |
| Object storage | Attachments | `STORAGE_BACKEND=local` (default: a writable directory, no extra infrastructure) or `s3` (AWS S3 or any S3-compatible service). Azure and GCS are not implemented. |
| SMTP / email provider | Notifications, password reset, email verification | `EMAIL_BACKEND=console` (default: logs the message instead of sending it) or `smtp`. |
| ClamAV (clamd) | Optional | `SCAN_BACKEND=clamav` scans attachment uploads; the default `none` reports every upload clean. |
| OTLP collector | Optional | Tracing is off unless `OTEL_EXPORTER_OTLP_ENDPOINT` is set. |

### Redis is used for four separate things

| Purpose | Setting | Default DB |
| --- | --- | --- |
| Cache / JWT blocklist | `REDIS_URL` | `/0` |
| Celery broker | `CELERY_BROKER_URL` | `/0` |
| Celery results | `CELERY_RESULT_BACKEND` | `/0` |
| Rate-limit counters | `RATELIMIT_REDIS_URL` (falls back to `REDIS_URL` with the DB index replaced by `/1`) | `/1` |

If Redis is unavailable: every request carrying a JWT is **rejected** (the blocklist cannot be checked, so auth fails closed), logout returns 503, `/health` and `/ready` return 503 (`/live` stays 200), and the rate limiter fails **open**.

## 3. Configuration (environment variables)

All configuration is via environment variables. `ENV` selects the config class.

### Required in `ENV=production`

The app refuses to start and logs every missing variable at once.

| Variable | Sensitive | Meaning |
| --- | --- | --- |
| `ENV` | No | `production` \| `development` \| `testing`. Unset or blank means **production** in every entrypoint (API, worker, `init_db`), so a deploy that forgot it fails closed and never seeds default credentials. Any other value is an error. Local development sets `ENV=development` explicitly. |
| `DATABASE_URL` | May embed credentials | SQLAlchemy URL, e.g. `postgresql://user:pass@host:5432/db` |
| `SECRET_KEY` | Secret | Flask secret. At least 32 characters of random data (for example `openssl rand -hex 32`). In production, startup fails if it is unset, shorter than 32 characters, a placeholder (contains `change-me`, `changeme`, `do-not-use`, `not-used-anywhere`, `your-secret` or `example`), or too predictable: fewer than 12 distinct characters, or a shorter block repeated (`aaaa…`, `abcabc…`). |
| `JWT_SECRET_KEY` | Secret | JWT signing key, HS256. In production it is **required**, must pass the same checks, and must **differ** from `SECRET_KEY`; there is no fallback to `SECRET_KEY` there (development and test configs still fall back). Every violation is reported in one startup error, naming the variable and never the value. |
| `JWT_SECRET_KEY_ID` | No (default `primary`) | The `kid` embedded in every token this instance signs. Part of key rotation — see below. |
| `JWT_RETIRED_SIGNING_KEYS` | Secret, optional | `kid=secret,kid=secret` pairs still accepted to verify an already-issued token, never used to sign a new one. Part of key rotation — see below. |
| `REDIS_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` | May embed credentials | Redis addresses. **Required in production, with no `localhost` fallback** (outside production they default to `redis://localhost:6379/0`). The rate-limit store derives from `REDIS_URL` unless `RATELIMIT_REDIS_URL` is set. |

Startup also refuses these production settings, all reported together with the missing variables:

- `EMAIL_BACKEND=console` and `CONSOLE_EMAIL_SHOW_BODY=true` (the console backend logs email content, which carries reset and verification tokens; outside production it logs only the body length unless `CONSOLE_EMAIL_SHOW_BODY=true`).
- `SCAN_BACKEND=none` (every upload would be served unscanned).
- An unset `METRICS_PORT`.
- An unset `REDIS_URL`, `CELERY_BROKER_URL` or `CELERY_RESULT_BACKEND` (no Redis fallback in production).
- `DB_SSLMODE=disable` or `allow`, and a `sslmode=disable` or `allow` parameter in `DATABASE_URL` (the database connection must use TLS; `prefer`, `require`, `verify-ca` and `verify-full` are accepted).
- `STORAGE_BACKEND=s3` without an explicit `STORAGE_S3_BUCKET` (or the deprecated `S3_BUCKET`): there is no default bucket name in production.
- A `SECRET_KEY` or `JWT_SECRET_KEY` that is too predictable (see their rows).
- `SMTP_USER` set while `SMTP_USE_TLS` is off (the password would be sent in clear).
- A `PASSWORD_RESET_URL` or `EMAIL_VERIFICATION_URL` template that puts `{token}` before the `#` (the token must be in the URL fragment).

### Common

Numeric settings (`SMTP_PORT`, `CLAMAV_PORT`, the circuit-breaker, digest, retention, scan-timeout, API-key, upload-quota, upload-rate, `/health` cache and token-TTL settings) and `STORAGE_S3_SSE` are checked once at startup, in every environment. A value that is not a whole number (written in ASCII digits), is out of range (ports 1 to 65535, `HEALTH_CACHE_SECONDS` 0 to 3600, every other one at least 1), is an unknown `STORAGE_S3_SSE` mode, or sets `API_KEY_DEFAULT_DAYS` above `API_KEY_MAX_DAYS` stops startup with one message that names every bad setting. Rate-limit strings (`RATELIMIT_DEFAULT`, `RATELIMIT_PER_USER`, `HEALTH_RATE_LIMIT`, `BURNDOWN_LIVE_RATE_LIMIT`) are checked the same way.

| Variable | Sensitive | Default | Meaning |
| --- | --- | --- | --- |
| `REDIS_URL` | May embed credentials | `redis://localhost:6379/0` (not in production, where it is required) | Cache and JWT blocklist |
| `CELERY_BROKER_URL` | May embed credentials | `redis://localhost:6379/0` (not in production, where it is required) | Celery broker |
| `CELERY_RESULT_BACKEND` | May embed credentials | `redis://localhost:6379/0` (not in production, where it is required) | Celery results |
| `CELERY_TASK_QUEUE` | No | `celery` | Queue this deployment publishes to and its worker consumes. Set a distinct value per blue/green slot or per tenant to isolate versions. |
| `RATELIMIT_REDIS_URL` | May embed credentials | derived from `REDIS_URL` | Rate-limit storage |
| `CORS_ORIGINS` | No | _(empty)_ | Comma-separated browser origin allowlist for `/api/*`. Empty = no cross-origin access (no `Access-Control-Allow-Origin` header is sent). In production a `*` entry stops startup. |
| `MAX_CONTENT_LENGTH` | No | `1048576` | Largest accepted request body in bytes (at least 1024). A larger body gets `413 {"error": "Request body too large", "max_bytes": N}`. |
| `BCRYPT_ROUNDS` | No | `12` | Password-hashing cost, 4 to 20; each +1 doubles the time to hash and to check a password. Production requires at least 10. Existing hashes keep their own cost and keep working. |
| `JWT_ACCESS_TOKEN_EXPIRES_SECONDS` | No | `3600` | Access-token lifetime, at least 60. |
| `RATELIMIT_DEFAULT` | No | `200 per day;50 per hour` | Per-IP limits for requests without a valid access token. |
| `RATELIMIT_PER_USER` | No | `1000 per hour` | Per-user limits for requests with one. |
| `LOGIN_LOCKOUT_THRESHOLD` | No | `5` | Consecutive failed logins for one username from one client address before that address is locked out of that name; `0` disables lockout (0 to 100). |
| `LOGIN_LOCKOUT_NAME_THRESHOLD` | No | `25` | Failed logins for a username counted across all addresses before the name is locked for everyone; `0` turns this lock off (0 to 1000). |
| `LOGIN_LOCKOUT_BASE_SECONDS` | No | `60` | Length of the first lock; it doubles with each further failure (1 to 3600). |
| `LOGIN_LOCKOUT_MAX_SECONDS` | No | `900` | Cap on a lock, and how long a quiet username keeps its failure count (not below the base; up to 86400). |
| `REFRESH_REUSE_GRACE_SECONDS` | No | `10` | Seconds after a refresh token is consumed during which presenting it again is refused but not treated as theft (0 to 300). |
| `JWT_REFRESH_TOKEN_EXPIRES_SECONDS` | No | `2592000` | Refresh-token lifetime (30 days), at least 60 and not shorter than the access lifetime. |
| `TRUSTED_PROXY_COUNT` | No | `0` | Number of reverse proxies in front of the app whose `X-Forwarded-For/Proto/Host` are trusted. `0` ignores those headers. A value that is not a non-negative integer stops startup. See _Reverse proxy / ingress requirements_. |
| `DB_POOL_SIZE` | No | `5` | Connections kept open per process. At least 1. |
| `DB_MAX_OVERFLOW` | No | `10` | Extra connections a process may open under load. At least 0. |
| `DB_POOL_TIMEOUT` | No | `30` | Seconds a request waits for a free connection before failing. At least 1. |
| `DB_POOL_RECYCLE` | No | `1800` | Seconds after which a connection is replaced; `-1` disables. |
| `DB_POOL_PRE_PING` | No | `true` | Test a pooled connection before use, so a connection killed by a database restart or an idle timeout is replaced instead of failing a request. |
| `CELERY_TASK_SOFT_TIME_LIMIT` | No | `30` | Seconds after which a task gets `SoftTimeLimitExceeded` so it can clean up. Must be lower than the hard limit. |
| `CELERY_TASK_TIME_LIMIT` | No | `60` | Seconds after which the task's child process is killed. |
| `CELERY_PREFETCH_MULTIPLIER` | No | `1` | Messages each worker process reserves ahead of running them. |
| `CELERY_VISIBILITY_TIMEOUT` | No | `3600` | Seconds Redis waits for an acknowledgement before redelivering an unacknowledged task. Must exceed the hard time limit, or a running task is redelivered. |
| `WEB_CONCURRENCY` | No | `2` | api only: gunicorn worker processes. |
| `GUNICORN_THREADS` | No | `2` | api only: threads per worker. Requests served at once = workers x threads. |
| `GUNICORN_TIMEOUT` | No | `120` | api only: seconds a worker may spend on one request before it is killed. |
| `GUNICORN_GRACEFUL_TIMEOUT` | No | `30` | api only: seconds workers get to finish in-flight requests after `SIGTERM`. Keep the orchestrator's termination grace period longer. |
| `METRICS_PORT` | No | _(unset)_ | api only: serve `/metrics` on this internal port (1024 to 65535, not 5000) from the gunicorn master, and return `404` for `/metrics` on port 5000. Required in production: startup fails without it, so `/metrics` is never on the public port. |
| `PROMETHEUS_MULTIPROC_DIR` | No | `<tmp>/nexusdeploy-prometheus` | api only: where gunicorn workers keep their metric files. Must be writable; wiped at gunicorn start. |
| `ENABLE_SWAGGER` | No | `false` in production | Exposes `/apidocs` |
| `LOG_LEVEL` | No | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`. An invalid value stops startup. |
| `LOG_FORMAT` | No | `text` | `text` or `json`. With `json` every log record the api, worker and beat write, and gunicorn's own access and error lines, is one JSON object. Output that is not a log record stays plain text: the worker entrypoint's start-up messages, `init_db`'s progress banner and Celery's start-up banner, each printed once at start. An invalid value stops startup. |
| `VERSION` | No | the image's build stamp, else the version in `src/version.py` (`0.1.0`) | Reported by `/`, `/health`. Both Dockerfiles take `--build-arg VERSION=<tag or git describe>`, bake it in as the default and as the `org.opencontainers.image.version` label; an image built without the argument (the Dockerfile's placeholder is `unknown`), or a blank `VERSION`, reports the source version. Setting `VERSION` at runtime overrides the stamp. Images built by this repo's CI are stamped with `git describe --tags --always`. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | No | _(unset)_ | Enables tracing when set |
| `OTEL_SERVICE_NAME` | No | `nexusdeploy` | Service name reported in traces. Read only when tracing is enabled. |
| `FLASK_DEBUG`, `SQLALCHEMY_ECHO` | No | off | Read only when `ENV=development`; both default to **off** and are opt-in (`FLASK_DEBUG=true` enables the interactive debugger). `SQLALCHEMY_ECHO=true` logs every SQL statement with its bind parameters, which include password hashes and emails. |
| `STORAGE_BACKEND` | No | `local` | Selects the storage adapter (`src/adapters/storage/`): `local` (filesystem, zero extra infrastructure) or `s3` (AWS S3 or any S3-compatible service). Validated at startup; an unknown value fails fast. Used by attachment upload/download/delete (F1). |
| `STORAGE_LOCAL_ROOT` | No | `./var/storage` | `local` backend only: the directory objects are written under. |
| `S3_ENDPOINT_URL` | No | _(unset, real AWS)_ | `s3` backend only: point at an S3-compatible service (MinIO, R2, ...) instead of AWS. |
| `BURNDOWN_LIVE_RATE_LIMIT` | No | `20 per hour` | api only: the per-user limit (a limiter string) on `GET /analytics/burndown` with a `days` other than the cached default; an invalid string stops startup. |
| `HEALTH_RATE_LIMIT`, `HEALTH_CACHE_SECONDS` | No | `60 per minute`, `5` | api only: `/health` is limited per client address (a limiter string such as `120 per minute`; over it is `429`) and its answer is reused for this many seconds per process (`0` turns the reuse off). A probe or monitor polling every few seconds is far below both; `/live`, `/ready` and `/metrics` are not limited. |
| `ATTACHMENT_QUOTA_BYTES`, `ATTACHMENT_UPLOADS_PER_HOUR` | No | `1073741824` (1 GiB), `60` | api only: the most storage one user's attachments may add up to (the next upload is `413`; deleting an attachment frees the space, and uploads in flight at the same moment can overshoot it slightly), and how many uploads one user may make an hour (`429`). |
| `STORAGE_S3_SSE`, `STORAGE_S3_KMS_KEY_ID` | No | _(unset)_ | `s3` backend only: send a server-side-encryption header on every upload (`AES256`, `aws:kms` or `aws:kms:dsse`; any other value stops startup), and the KMS key id for the `aws:kms` modes. Leave unset for an S3-compatible service that refuses the header; AWS encrypts new objects by default anyway. |
| `STORAGE_S3_REGION`, `STORAGE_S3_BUCKET` | No (the bucket is required in production) | `us-east-1`, `nexusdeploy-attachments` outside production; no bucket default in production | `s3` backend only. **Deprecated aliases** `AWS_REGION`, `S3_BUCKET` are read as a fallback when the `STORAGE_S3_*` name is unset, kept for one release; the `STORAGE_S3_*` name wins when both are set. |
| `EMAIL_BACKEND` | No | `console` | Selects the email adapter (`src/adapters/email/`): `console` (logs instead of sending) or `smtp`. Validated at startup; an unknown value fails fast. Used by the notification service (F2) for task-assignment and comment emails. In production `console` is refused at startup (it logs email content). |
| `EMAIL_FROM_ADDR` | No | `no-reply@nexusdeploy.local` | `smtp` backend only: the `From` address. |
| `SMTP_HOST`, `SMTP_PORT` | No | `localhost`, `25` | `smtp` backend only. |
| `SMTP_USER`, `SMTP_PASSWORD` | No, Secret | _(unset)_ | `smtp` backend only; omit for an unauthenticated relay or a local dev catcher (MailHog, Mailpit). |
| `SMTP_USE_TLS` | No | `false` | `smtp` backend only: `STARTTLS` before authenticating. |
| `SCAN_BACKEND` | No | `none` | Selects the malware-scan adapter (`src/adapters/scan/`): `none` (reports every upload clean without scanning — fine for local dev, not for a real deployment) or `clamav` (speaks clamd's INSTREAM protocol directly, no client library). Validated at startup; an unknown value fails fast. Used by the attachment scan task (F1): an upload is quarantined (`scan_status="pending"`, not downloadable) until the scan sets it `clean` or `infected`. In production `none` is refused at startup; use `clamav`. |
| `CLAMAV_HOST`, `CLAMAV_PORT` | No | `localhost`, `3310` | `clamav` backend only. clamd's protocol has no authentication and no encryption: run it on a private network reachable only from the workers, never on a public address. The worker reads at most 4096 bytes of its reply and treats a longer one as a scan failure. |
| `DUE_SOON_WINDOW_HOURS` | No | `24` | worker/beat only: how far ahead `send-due-soon-digest` (F3) looks. |
| `NOTIFICATION_RETENTION_DAYS` | No | `90` | worker/beat only: how old a `Notification` row (read or not) must be before `purge-old-notifications` (F3) deletes it. |
| `API_KEY_DEFAULT_DAYS`, `API_KEY_MAX_DAYS`, `API_KEY_MAX_ACTIVE` | No | `90`, `365`, `10` | api only: how long a new API key lives when it does not ask (`expires_in_days` on `POST /api-keys`), the longest life it may ask for, and how many active (not revoked, not expired) keys one user may hold; the next `POST /api-keys` is `409`. |
| `PASSWORD_RESET_TTL_SECONDS`, `EMAIL_VERIFICATION_TTL_SECONDS` | No | `1800`, `172800` | How long a password-reset or email-verification token is valid. |
| `PASSWORD_RESET_URL`, `EMAIL_VERIFICATION_URL` | No | unset | Front-end page templates containing `{token}`, used as the link in those emails. In production the token must follow `#` (for example `https://app.example.com/reset#token={token}`), so it stays out of query strings and logs. Unset, the email carries the bare token. |
| `ATTACHMENT_SCAN_TIMEOUT_MINUTES` | No | `60` | worker/beat only: how long an attachment may sit `scan_status="pending"` before `cleanup-stale-attachment-scans` (F3) re-queues its scan. |
| `WEBHOOK_URL` | No | _(unset)_ | worker only: where `tasks.deliver_webhook` (G2) POSTs. Unset, the task is a no-op — the feature is off by default. Must be `https`, or `http` to localhost, a loopback or a private address (anything else is refused, and stops production startup); other schemes such as `file` are never opened. |
| `WEBHOOK_SECRET` | No (required in production when `WEBHOOK_URL` is set), Secret | _(unset)_ | worker only: HMAC-SHA256 key for the `X-Webhook-Signature` header. Unset outside production, the webhook is sent unsigned (legitimate for a receiver on a private network). |
| `CIRCUIT_BREAKER_FAILURE_THRESHOLD` | No | `5` | Consecutive failures (of the `smtp` email backend, the `s3` storage backend, or the webhook) before that call's breaker opens. |
| `CIRCUIT_BREAKER_OPEN_SECONDS` | No | `60` | Seconds an open breaker stays open, failing fast without attempting the call, before the next call is let through as a trial. |

**Sensitive:** **Secret** = a credential or signing key. **May embed credentials** = a URL that can carry a password in its userinfo (the app redacts these when it logs them). **No** = plain configuration. Treat the first two kinds as secrets.

The storage, email and scan adapters (X2, F1, F2) are startup-validated and covered by a contract-test suite that runs against every implementation (`tests/adapters/`, MinIO, MailHog and ClamAV in CI). All three are live: storage and scan back the attachment endpoints; email backs the notification service (`src/services/notifications.py`), called from the existing assignment and comment Celery tasks. `STORAGE_S3_REGION`/`STORAGE_S3_BUCKET` alone (without `STORAGE_BACKEND=s3`) do nothing: the app starts fine with them unset. `src/services/s3_service.py` (`S3Service`), an earlier, unused S3 helper, was removed in X3 — `S3StorageBackend` replaces it.

### Database initialisation (`init_db`)

| Variable | Sensitive | Meaning |
| --- | --- | --- |
| `DB_MASTER_USER`, `DB_MASTER_PASSWORD` | No, Secret | Privileged DB credentials. `init_db` uses them to create the app role and to **run the migrations**, so this user owns the tables. Required whenever `DB_APP_USER` is set; keep them out of long-running pods (see Migrations). |
| `DB_APP_USER`, `DB_APP_PASSWORD` | No, Secret | Least-privilege role the app runs as: `SELECT`, `INSERT`, `UPDATE`, `DELETE` on the tables and use of the sequences, and **no `CREATE` on schema `public`**, so it cannot drop a table or add an object. If unset, role creation is skipped and the migrations run as the user in `DATABASE_URL` (local development). |
| `DB_SSLMODE` | No | TLS mode for the privileged connection `init_db` opens to create the app role: `disable`, `allow`, `prefer`, `require` (default), `verify-ca` or `verify-full` (for the last two set libpq's `PGSSLROOTCERT`). Unset, the `sslmode` parameter of `DATABASE_URL` is used if it has one, then `require`. An invalid value stops `init_db`. **In production `disable` and `allow` are refused** (here and in the app, which also checks the `sslmode` parameter of `DATABASE_URL`). |
| `SEED_DB` | No | `true` to seed sample data in production (default off). |
| `SEED_ADMIN_PASSWORD`, `SEED_MANAGER_PASSWORD`, `SEED_DEV_PASSWORD` | Secret | **Required** to seed any non-`development` environment. Seeding fails closed without them. Without them, `ENV=development` uses public defaults only on a local database (localhost, 127.0.0.1, ::1, SQLite) or when `ALLOW_DEFAULT_SEED=true`. |
| `SKIP_INIT_DB` | No | `true` makes the worker entrypoint skip initialisation. |
| `ALLOW_DEFAULT_SEED` | No | `true` allows the public default seed passwords on a non-local database in `ENV=development` (throwaway environments only). |
| `SMOKE_USER`, `SMOKE_PASSWORD` | No, Secret | The smoke-test probe account. `init_db` creates or updates it as a developer when set; both are needed together. |
| `SEED_DEMO_PASSWORD` | Secret | Shared password for `seed_demo` (`--password` also works, but a flag can land in shell history). |

The privileged connection defaults to `sslmode=require`, as it always did. A database without TLS (typical local development) needs `DB_SSLMODE=disable` with `ENV=development`: without it `init_db` stops with `server does not support SSL, but SSL was required`. With `ENV=production` (or `ENV` unset) `disable` and `allow` are refused outright: give the database TLS. This setting only affects that connection; the app's own connection uses whatever `DATABASE_URL` says.

### Secrets

Secrets are read from environment variables, or from files: for each variable below, `<NAME>_FILE` may name a file whose contents are the value (Kubernetes Secret volume, Docker secret, Vault agent, a cloud secret sidecar). The file is read once at startup by every entrypoint (api, worker, beat, `init_db`, the one-shot tasks). Only trailing newlines are stripped. A missing, unreadable, empty or non-UTF-8 file stops startup, all problems reported at once and no value echoed; setting `<NAME>` and `<NAME>_FILE` to different values is also an error rather than a precedence rule (the same value is fine, because child processes inherit both).

Resolved names: `SECRET_KEY`, `JWT_SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, `RATELIMIT_REDIS_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`, `DB_MASTER_PASSWORD`, `DB_APP_PASSWORD`, `SEED_ADMIN_PASSWORD`, `SEED_MANAGER_PASSWORD`, `SEED_DEV_PASSWORD`, `SMTP_PASSWORD`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `WEBHOOK_SECRET`. No other `*_FILE` variable has any effect. Injecting them as plain environment variables still works everywhere.

## 4. HTTP surface

Base path for the API: `/api/v1`. JSON in, JSON out. Authentication is `Authorization: Bearer <access token>`, or `X-Api-Key: <key>` on the small set of routes that accept one (G6, §"API keys" below).

### Operational endpoints (unauthenticated, not rate limited)

| Path | Behaviour | Use for |
| --- | --- | --- |
| `GET /health` | `200` only if the database **and** Redis respond, else `503`. Body: `{status, database, redis, version, environment}`. Limited per client address and cached for a few seconds (`HEALTH_RATE_LIMIT`, `HEALTH_CACHE_SECONDS`), so an outage can take up to that long to show | Dependency health, monitoring, smoke tests |
| `GET /live` | Always `200 {"alive": true}`. Touches no dependency. | Liveness probe |
| `GET /ready` | `200` only if the database and Redis respond **and** the schema is at the migration head this build ships; else `503`. Body: `{ready, database, redis, migrations}` where `migrations` is `at_head`, `ahead`, `behind` or `unknown`. `ahead` (the database is at a revision this build does not know, as after a rollback to an older image) counts as ready because migrations are expand-only. | Readiness probe, traffic gating |
| `GET /metrics` | Prometheus text format, aggregated across the api's worker processes. Returns `404` on the public port when `METRICS_PORT` is set (it is then served on that internal port). | Prometheus scrape |
| `GET /` | Service info | Sanity check |
| `GET /apidocs` | Swagger UI, only if `ENABLE_SWAGGER=true` | Humans |

**Probe guidance (important).** Use `/live` for liveness: it touches nothing, so a Postgres or Redis outage never restarts a healthy pod. Use `/ready` for readiness and traffic gating: a pod whose schema is behind (the one-shot `-m src.init_db` has not run yet) or whose dependencies are down is taken out of rotation without being restarted. Never use `/health` or `/ready` as a liveness probe. `/health` remains the dependency check for monitors and smoke tests. **Change from earlier builds:** `/ready` used to return `200` unconditionally; a consumer that used it for liveness must switch to `/live`.

The Docker `HEALTHCHECK` in `Dockerfile` calls `healthcheck.py`, which requests `http://localhost:5000/health`. The `HEALTHCHECK` parameters in the `Dockerfile` are: interval 30 s, timeout 5 s, start period 60 s, 3 retries. Orchestrators that ignore `HEALTHCHECK` (Kubernetes, Nomad) must define their own probes.

### API resources (Current)

| Resource | Endpoints |
| --- | --- |
| Auth | `POST /auth/register`, `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout`, `GET /auth/me`, `POST /auth/password-reset/request`, `POST /auth/password-reset/confirm`, `POST /auth/verify-email/request`, `POST /auth/verify-email/confirm` |
| Users | `GET /users`, `GET/PUT/DELETE /users/{id}`, `GET /users/{id}/export`, `POST /users/{id}/erase` |
| Teams | `GET/POST /teams`, `GET/PUT /teams/{id}` |
| Projects | `GET/POST /projects`, `GET/PUT /projects/{id}` |
| Tasks | `GET/POST /tasks`, `GET/PUT/DELETE /tasks/{id}`, `GET /tasks/{id}/subtasks` |
| Time entries | `GET/POST /tasks/{id}/time-entries` |
| Comments | `GET/POST /tasks/{id}/comments` |
| Attachments | `GET/POST /tasks/{id}/attachments`, `GET /attachments/{id}/download`, `DELETE /attachments/{id}` |
| Watchers | `GET /tasks/{id}/watchers`, `POST/DELETE /tasks/{id}/watch` |
| Notifications | `GET /notifications` (`?unread=true` to filter), `PUT /notifications/{id}/read` |
| Search | `GET /search?q=<term>` (tasks and projects) |
| Export/Import | `GET /tasks/export` (`?format=csv\|json`), `POST /tasks/import` (CSV) |
| Analytics | `GET /analytics/workload`, `GET /analytics/cycle-time`, `GET /analytics/burndown` (`?team_id=`, staff only) |
| Activity | `GET /projects/{id}/activity` |
| API keys | `POST /api-keys`, `GET /api-keys`, `DELETE /api-keys/{id}` |

**Text fields are validated** (`400 {"error": "<field> ..."}`, never a `500`). A field must be a JSON string (a number, boolean, list or object is rejected). Task `title`, project `name`, team `name` and comment `content` must not be blank, and title and names are stored trimmed. Maximum lengths in characters: task `title` 200, project `name` 200, team `name` 100, `full_name` 200, `description` 10000 (tasks, projects, teams), comment `content` 10000. `description` and `full_name` may be blank or `null`. Login requires string `username` and `password` (`400` otherwise); a password longer than 72 bytes is simply an invalid credential (`401`). Numeric ids must be integers (a boolean, or a number with a fractional part such as `1.9`, is rejected; it used to be truncated).

**Validation errors.** Every request body (registration, login, and task, comment, project, team and user writes) is validated by a schema. A failure is `400 {"error": "<message>", "errors": {"<field>": "<message>"}}`: `error` is the first problem, or `Missing required fields: a, b` when fields are absent, and `errors` names every failing field so a client can show them all at once. Fields the endpoint does not know are ignored, so a registration cannot set `role` or `is_active`. On `PUT /users/{id}` the fields `role`, `is_active` and `team_id` are checked and applied only for an admin caller; for anyone else they are ignored, as before, whatever they contain. Authorization is checked before the body, so a caller without access gets `403` whatever the body holds. A task `due_date` of `""` is now a `400` (it used to be read as no date); send `null` to clear it.

**Error envelope (G7, first slice).** Every error response from this API, whatever the status code, carries an `error` string field (extra fields such as `errors` or `retry_after` are added where noted elsewhere on this page). This was already true of every handler this app writes itself; the one gap was flask-jwt-extended's own token checks (missing, malformed or expired token; a revoked token), which by default return only `{"msg": "..."}`. Those four responses now carry `error` alongside `msg`, same value, same status code (`401` for missing/expired/revoked, `422` for malformed) — additive, not a rename, so an existing client reading `msg` sees no difference.

**Identifiers.** Registration requires an email that looks like `name@example.com` (ASCII, at most 120 characters) and a username of 3 to 50 ASCII letters, digits, `.`, `_` or `-`, starting with a letter or digit; anything else is a `400` naming the field. Both are stored **lowercase**, returned lowercase, and unique regardless of case (`Alice` and `alice` are one account, a `409`). A taken email or a taken username answers the same `409 {"error": "Email or username is not available"}`, so the response does not say which field matched. Login matches the username case-insensitively and ignores surrounding whitespace. A login for a username that does not exist does the same password-hashing work as one for a real user with the wrong password and returns the same `401` body, so neither the response nor its timing reveals which usernames exist (measured at cost 12: about 204 ms for a real user, 224 ms for an unknown one; before, 210 ms against 1 ms). The database enforces the case-insensitive uniqueness too (unique indexes on `lower(username)` and `lower(email)`).

**Attachments.** `POST /tasks/{id}/attachments` takes `multipart/form-data` with a `file` field: at most 25 MB, and one of a conservative MIME allow-list (common office documents and images — not scripts, executables or archives). A new attachment is `scan_status: "pending"`; a Celery task scans it via `SCAN_BACKEND` (§3) and sets it `clean` or `infected`. `GET /attachments/{id}/download` is refused with `409` until `scan_status` is `clean` — quarantined until scanned, permanently blocked if infected. An infected file is removed from storage immediately and logged to `audit_logs` (`action="scan_infected"`); a scan that fails after retries is logged `scan_failed` and left `error`, never silently `clean`. Download redirects to a presigned URL when the storage backend offers one, otherwise streams the object. Deleting an attachment is staff-only (admin or manager); upload, list and download follow the same team scoping as tasks.

**Activity feed (G4).** `GET /projects/{id}/activity` (team-scoped like `GET /projects/{id}`) — paginated `audit_logs` entries for the project itself, its tasks, and those tasks' comments and attachments, newest first, same shape as the other list endpoints.

**Analytics (G5).** Both endpoints are admin or manager only (`403` for anyone else); a manager sees only their own team, an admin may pass `?team_id=` to see any team (defaulting to their own, if they have one; `400` with neither). Both are served from a Redis cache beat refreshes every 10 minutes (`tasks.refresh_workload_analytics`, one snapshot per team per endpoint); a cache miss (nothing cached yet, or a Redis outage) falls back to computing it live in the request rather than failing.

- `GET /analytics/workload` — task counts by status, overall and per assignee, for a team.
- `GET /analytics/cycle-time` — for the team's `done` tasks that have a `completed_at` stamp, `completed_tasks` (the count), `average_hours` and `median_hours` from `created_at` to `completed_at`. All three are `null` when the team has no completed tasks yet. A task marked `done` without a `completed_at` (only possible via a direct database write, not through the API) is excluded rather than guessed at.
- `GET /analytics/burndown?days=` (default 14, max 30; `400` above) — a daily series, oldest first, of `created_count`, `completed_count` and `open_count` for the team, reconstructed from each task's `created_at`/`completed_at` rather than a snapshot table, so no history is lost even for a day nobody queried at the time. Only the default 14-day window is cached and beat-refreshed; any other `days` value is computed live on every request and is rate limited per user (`BURNDOWN_LIVE_RATE_LIMIT`, default `20 per hour`; over it is `429`). The default window and a rejected `days` do not count against that limit.

**Task watchers (G4, one slice).** `POST /tasks/{id}/watch` and `DELETE /tasks/{id}/watch` (idempotent both ways) let the caller watch or unwatch a task; `GET /tasks/{id}/watchers` lists who is watching. All three follow the same team-visibility rule as the task itself. Watching adds a recipient for that task's comment notifications, alongside the assignee (see "Notifications" above) — nothing else changes for a watcher today.

**Mentions (G4).** Writing `@username` in a comment notifies that user, if they are a real, active member of the task's own team — an unknown username, or a real user on a different team, resolves to nothing rather than an error. A mentioned recipient gets the more specific "mention" notification instead of the plain comment one, even if they are also the assignee or a watcher: one notification per comment per person, never two. `'.'` is a valid username character, so `@bob.` at the end of a sentence captures the trailing period as part of the username — a deliberate tradeoff (a missed mention on a sloppy sentence ending, rather than second-guessing where a username ends).

**Subtasks (G4, one slice).** `POST /tasks` and `PUT /tasks/{id}` accept an optional `parent_task_id`; `GET /tasks/{id}/subtasks` lists a task's own subtasks. Single-level only by design: a subtask cannot itself have a `parent_task_id` set (no nesting past one, so no cycle to detect), and a task that already has subtasks cannot become a subtask itself. A parent must be in the same project as its subtask — the same team-boundary reasoning as an assignee. Deleting a parent task detaches its subtasks (`parent_task_id` set to `null`) rather than deleting them.

**Status workflow (G4, one slice).** `PUT /tasks/{id}` with a `status` enforces a transition graph, not an arbitrary jump: `todo → in_progress`, `in_progress → todo | in_review`, `in_review → in_progress | done`, `done → in_progress` (reopen). Setting a status equal to the current one is always a no-op (`200`); anything not in the graph is `400`. Checked only on update — `POST /tasks` may still create a task at any status (importing already-finished work, for example), which is a deliberate scope line, not an oversight.

**Time tracking (G4, one slice).** `POST /tasks/{id}/time-entries` logs `minutes` (1 to 1440, i.e. up to 24h per entry — a sanity cap against a fat-fingered value, not a claim about how long a task may take) and an optional `note`; `GET /tasks/{id}/time-entries` lists a task's entries and their `total_minutes`, and `GET /tasks/{id}` carries the same `total_minutes` on the task itself. Entries are an immutable log, the same approach as comments: no edit or delete endpoint — a correction is a new entry, not a change to an old one.

**Task labels (G4, one slice).** `POST /tasks` and `PUT /tasks/{id}` accept an optional `labels` array of strings: each trimmed, non-empty, at most 50 characters, at most 20 per task; case-insensitive duplicates ("Bug"/"bug") collapse to the first spelling seen, order otherwise preserved. `null`/omitted on create means no labels; omitted on update leaves the existing labels untouched, an explicit `[]` clears them. Free-form, not a fixed vocabulary — a project's labels vary by team, so there is nothing to validate against except shape and size. There is no server-side filter by label yet (`GET /tasks?label=`) — cross-dialect JSON containment queries differ enough between SQLite and PostgreSQL that it is left as its own follow-up rather than folded into this slice.

**Team archive (G4, one slice).** `PUT /teams/{id}` (admin only) now also accepts `status` (`active` or `archived`), matching the project resource's existing `active`/`archived`/`on_hold` status field. An archived team is otherwise unrestricted today: no route treats it differently, the same as an archived project — this is bookkeeping, not a lifecycle gate (yet). There is no hard delete for a team, matching the existing project behavior.

**Export and import (G3).** `GET /tasks/export?format=csv|json` (default `csv`) returns the caller's visible tasks (team-scoped like `GET /tasks`; an admin sees every team), newest first, capped at 5000 rows. Generated synchronously in the request, not by a Celery job with a storage-backed download link — at today's data volumes that stays well under a second; an async job is deferred until real usage shows otherwise, the same "don't build it until it's needed" call as G2's outbox. `POST /tasks/import` (`multipart/form-data`, field `file`, a CSV with `title` and `project_id` columns required, the rest matching `POST /tasks`) validates and creates each row independently, capped at 1000 rows: one bad or out-of-team row does not fail the rest, and the response lists every row's outcome (`{"created": [...], "errors": [{"row": N, "error": "..."}], "created_count": N, "error_count": N}`). **Formula escape:** export puts a `'` in front of any cell a spreadsheet would run as a formula (one that starts with `=`, `+`, `-` or `@` after any quotes and whitespace), and import removes exactly one such `'`, only from a cell that export would have escaped, so a file exported and imported again gives back the same titles and descriptions (a title that really starts with a quote, such as `'=1`, is exported as `''=1`). A cell that merely starts with a quote, such as `'hello`, is imported as typed.

**Webhook (G2).** Assigning a task (on create or update) also queues `tasks.deliver_webhook`, which `POST`s `{"event": "task.assigned", "data": {task_id, title, project_id, assignee_id}}` to `WEBHOOK_URL` (§3) — a no-op when unset. Every request carries `X-Webhook-Timestamp: <Unix seconds>`, and when `WEBHOOK_SECRET` is set `X-Webhook-Signature: sha256=<hex>`, the HMAC-SHA256 of `<timestamp>.<raw body>`. A receiver recomputes it over the timestamp header and the exact body, compares in constant time, and rejects a timestamp older than a few minutes, so a captured request cannot be replayed later. No transactional outbox: it is dispatched from the request path after the database commit, exactly like the existing assignment email, and a broker failure at that moment is logged, not raised — the request that made the change still succeeds. Delivery reuses the task-retry and dead-letter mechanism every Celery task already has (§6 "Task retries and dead letters"): a connection failure, timeout or `5xx` response is retried with backoff; a `4xx` response is treated as a bug in the payload and fails at once, landing in the `dead_letter:<queue>` Redis list like any other permanently-failed task. Only this one event exists today; other events (creation, comments, other entities) are **Planned**.

**API keys (G6).** `POST /api-keys {name, scope}` creates a key (`scope` defaults to, and today can only be, `"read"`) and returns the plaintext exactly once, in that response — it is never stored, only its SHA-256 hash, and cannot be recovered later, only revoked and replaced. `GET /api-keys` lists the caller's own keys (id, name, scope, timestamps — never the plaintext or hash); `DELETE /api-keys/{id}` revokes one, idempotently, and is allowed for the key's own owner or an admin. A key authenticates a request via `X-Api-Key: <key>` **instead of** a JWT, as the caller's own user, on exactly two read-only routes today: `GET /search` and `GET /tasks/export` — not `POST /tasks/import` or anything else, and never JWT-only routes with no explicit key support. An unknown or revoked key is `401`; a key whose scope does not cover the route is `403` (moot today, since `"read"` is the only scope and both retrofitted routes are reads). Meant for a server-to-server integration (a reporting job, a sync script), not a person — there is no login flow for a key. A write scope, and key support on more routes, are **Planned**.

**ETag / If-Match (G6).** `GET /tasks/{id}` and `GET /projects/{id}` carry a strong `ETag` header (derived from the row's id and `updated_at`, no new column). `PUT` on either accepts an optional `If-Match` header: `*`, or a comma-separated list of tags, passes when one of them is the row's current `ETag`; otherwise the response is `412` and the update does not happen — the caller last read a version of the row that something else has since changed. The check and the write run under a row lock, so two concurrent PUTs cannot both pass the same precondition. No `If-Match` header means no precondition was asked for, and the update proceeds as before. Not yet on comments, attachments, teams or users — **Planned**.

**Idempotency-Key.** `POST /tasks` and `POST /projects` accept an optional `Idempotency-Key` header. A retry with the same key and the same request body, from the same user, on the same route, replays the first response (same status, same body) instead of creating a second row; the same key with a **different** body is `409`. Scoped per user, so two clients that happen to choose the same key never see each other's response. While the first request is still running, a second one with the same key and body is `409 {"error": "request in progress"}` and creates nothing; retry after a moment and it replays the finished response. The key is reserved for 60 seconds only, so a request that dies does not hold it, and a request that ends without creating anything (a `4xx` or an error) gives the key back, so a corrected retry can reuse it. Backed by Redis, a finished response is kept for 24 hours; a Redis outage fails open (the request is processed normally, exactly as it would be without this header at all) rather than blocking the caller. Not yet on the other POST routes (comments, attachments) — **Planned**.

**Search.** `GET /search?q=<term>` (2 to 200 characters, else `400`) matches task `title`/`description` and project `name`, scoped the same as the list endpoints (an admin sees every team, everyone else only their own), each capped at 20 results. On PostgreSQL it ranks by `to_tsvector`/`plainto_tsquery` full-text search (built into Postgres core, no extension needed); against SQLite (local dev, the default test run) it falls back to a case-insensitive substring match with no ranking. There is no trigram/fuzzy matching (`pg_trgm`): that needs a Postgres extension installed with elevated privilege, which the app's least-privilege runtime role does not have and `init_db` does not request.

**Notifications.** Five events each write an in-app `Notification` row (always) and, unless the recipient opted out, send an email via `EMAIL_BACKEND` (§3): task assignment, new comments and mentions (immediate, from the request path), and a due-soon digest and an overdue digest (beat-scheduled, F3 — one aggregated notification per user per run, not one per task). A new comment notifies the task's assignee and every one of its watchers (G4), except whoever wrote the comment and except anyone it @mentions (see "Mentions" above — a mentioned recipient gets that event instead); each recipient is notified once even if they qualify more than one way. Opt-out is per event type: `PUT /users/{id}` accepts `notify_email_on_assignment`, `notify_email_on_comment`, `notify_email_on_due_soon`, `notify_email_on_overdue` and `notify_email_on_mention` (booleans, default `true`) on your own profile; there is no in-app opt-out. `GET /notifications` lists the caller's own notifications only, newest first, paginated the same way as other list endpoints; `PUT /notifications/{id}/read` answers `404` for a notification that belongs to someone else, as for one that does not exist. Notifications older than `NOTIFICATION_RETENTION_DAYS` are purged regardless of read state.

**Sessions.** Tokens carry the user's `token_version` (the `tv` claim). Deactivating a user, or changing their password (by themselves or by an admin, through `PUT /users/{id}`), raises it, which revokes **every** access and refresh token of that user at once, the caller's own included. After a password change the client must log in again; a request with an old token gets `401`. **Who may set a password:** changing your own through `PUT /users/{id}` needs `current_password` in the body next to `password` (missing or wrong is `400`, nothing is changed), so a stolen access token alone cannot take the account; this applies to admins changing their own too. An admin may set a non-admin's password without it (the change is audited as `password_set`, with no password in the log); an admin's password is changed only through the password-reset email, and `PUT` for another admin's password is `403`.

**GDPR data portability and erasure (backlog).** `GET /users/{id}/export` (self or admin) returns everything the app has that references that user: their profile, the tasks they created and are assigned, their comments, the tasks they watch, their notifications, and their logged time entries — a data-portability export, not a database dump (`audit_logs` entries about the user are not included; they are the app's own operational record, not the user's own data). `POST /users/{id}/erase` (self or admin, idempotent) replaces `email`, `username` and `full_name` with an anonymised placeholder (`erased-user-{id}@erased.invalid`) replaces the password with an unusable one, ends every token and API key the user holds, and deactivates the account, the same last-active-admin guard as `DELETE /users/{id}` (D8). Content the user created is **not** deleted — it stays, attributed to the erased placeholder identity, the same "no hard delete" choice already made for tasks and teams; deleting it would remove other people's legitimate project history along with it. Full deletion of a user's content is not provided.

**Login lockout.** After `LOGIN_LOCKOUT_THRESHOLD` (default 5) consecutive failed logins for a username from one client address, that address is locked out of that name; failures counted across all addresses lock the name for everyone only at `LOGIN_LOCKOUT_NAME_THRESHOLD` (default 25), so someone failing on purpose from their own address cannot lock the account's owner out, while a guesser spreading attempts over many addresses still hits the name-wide lock. A lock: login is refused with `429 {"error": ..., "retry_after": N}` and a `Retry-After` header **before the password is checked**, so a correct guess after the lock gains nothing. The first lock lasts `LOGIN_LOCKOUT_BASE_SECONDS` (60) and each further failure after the lock expires doubles it, up to `LOGIN_LOCKOUT_MAX_SECONDS` (900); the failure count is forgotten after that long without a failure. A successful login clears the caller's own address-and-name counter and the name's. The counters are keyed by the username as typed (trimmed, lowercase), not by the account, so an unknown username locks exactly like a real one and the lockout does not reveal which usernames exist. Each lock writes one `login_locked` row to `audit_logs`. `LOGIN_LOCKOUT_THRESHOLD=0` turns it off. State is in Redis; if Redis is unavailable lockout is skipped (logged) and the password check alone decides, unlike token checks, which fail closed. **Trade-off:** with `LOGIN_LOCKOUT_NAME_THRESHOLD` failures from many addresses anyone can still lock a known username for everyone, for at most `LOGIN_LOCKOUT_MAX_SECONDS` at a time; the per-IP rate limits still apply on top. The address is `request.remote_addr`, so behind a proxy set `TRUSTED_PROXY_COUNT` or every client shares the proxy's address.

**Password reset and email verification.** `POST /auth/password-reset/request {email}` always answers `202`, whether or not the address has an account, and emails a token to an active account. `POST /auth/password-reset/confirm {token, password}` sets the new password, ends every session opened with the old one, clears a login lockout, and also marks the address verified. A reset token works once (it is bound to the current password hash) and expires after `PASSWORD_RESET_TTL_SECONDS`; a bad, used or expired token is `400`. Registering emails a verification token; `POST /auth/verify-email/confirm {token}` (no login needed) sets `email_verified` on the user and works once: the same token, or any token for an address already verified, is `400`, and `POST /auth/verify-email/request` (authenticated) sends another. Verification is informational: login does not require it. Tokens are signed with `SECRET_KEY`, stateless, and never sit in the broker (the task is queued by user id and builds the token itself; every reset request queues one task, with the placeholder id `0` for an address that has no active account, so the work does not differ between addresses and the task does nothing for `0`). Both request endpoints are limited to 5 per hour and both confirm endpoints to 10 per hour.

**Refresh tokens are single use.** `POST /auth/refresh` consumes the refresh token it is called with and returns `{access_token, refresh_token}`; the client must store and use the **new** refresh token next time. Every login starts a token _family_ (the `fid` claim) and each refresh stays in it. Presenting a refresh token that was already consumed means two parties hold it, so the app revokes every token of that family (the user logs in again) and writes a `refresh_token_reuse` row to `audit_logs`. A replay within `REFRESH_REUSE_GRACE_SECONDS` (default 10) of the consumption is only refused, not treated as theft, so a client retrying after a lost response is not signed out. Two simultaneous refreshes with one token have exactly one winner, across all API processes (verified against 2 gunicorn workers and Redis: 12 parallel requests gave one `200` and eleven `401`). `logout` ends the whole family. A refresh token issued before this change has no family; its first refresh starts one. Every refused token gets the usual `401 {"msg": "Token has been revoked"}`. **A client that keeps reusing its first refresh token will be signed out after the grace period.** State is kept in Redis (`refresh_used:<jti>`, `family_revoked:<fid>`), expiring with the tokens.

**Timestamps** (`created_at`, `updated_at`, `due_date`, `completed_at`, audit and comment times) are UTC and carry an offset: `2026-01-31T14:30:00+00:00`. A `due_date` you send may carry an offset (`+05:30`, `Z`), which is converted to UTC, or none, which is read as UTC. On PostgreSQL the columns are `timestamptz` (migration `f1b8c6d3a297` converts them in place, reading the existing values as UTC; each table is locked briefly while it is rewritten, and the previous app version keeps working against the new columns during a rolling deploy).

**Pagination.** The list endpoints (`/projects`, `/tasks`, `/teams`, `/users`) take `page` (default 1) and `per_page` (default 20, at most 100) and answer with `total`, `pages` and `current_page`. A missing, non-numeric, zero or negative value falls back to the default instead of failing the request, and the same rules apply to every list endpoint. A page past the end returns an empty list. Lists are newest first, and rows created at the same instant come highest id first, so paging through them never repeats or skips a row.

**Cursor pagination (G7).** An opt-in `cursor` query param on `/tasks`, `/projects`, `/teams`, `/users` and `/notifications` switches to keyset pagination: pass the `next_cursor` from a previous response to get the page after it, in the same `created_at`/`id` order as offset mode, immune to the row-count drift an `OFFSET` has when rows are inserted between requests. `page` is ignored once `cursor` is present (`per_page` still applies), and the response carries only the item list and `next_cursor` — no `total`/`pages`/`current_page`, since a keyset walk does not compute a cheap total. Every response, offset or cursor mode, carries `next_cursor` (`null` on the last page), so a client can switch into cursor mode starting from any ordinary `page=1` call. An unrecognised or tampered `cursor` value is `400`. One shared helper (`src/utils/pagination.py`'s `cursor_paginate`) backs every endpoint but `/tasks`, which predates it and keeps its own copy of the same logic — not retrofitted, to avoid touching already-shipped, tested code for a pure refactor.

Roles: `admin`, `manager`, `developer`. Every mutation writes to `audit_logs`. Every route requires a valid access token for an active account, except `/auth/login`, `/auth/register`, the password-reset and `verify-email/confirm` routes (their token is the credential), `/auth/refresh` (a refresh token) and the operational endpoints; a token from before a password change or deactivation is refused, and so is an unexpired token whose account has been disabled (`403 Account is disabled`), on the team reads too. Task, project and comment routes are scoped to the caller's team (a manager or developer of another team, or with no team, gets `404 Not found`, the same response as for an id that does not exist, so ids cannot be probed; admins see everything). **The directory is scoped to the caller's team.** `GET /users` returns an admin every user and a manager only the users of their own team (with emails; a manager with no team gets an empty list). `GET /teams` returns an admin every team and anyone else only their own. `GET /teams/{id}` and `GET /users/{id}` refuse anyone but an admin unless the team is theirs, or the user is themselves or a member of their team (`404 Not found`); a user with no team can read only themselves. Email addresses are shown to staff and to the user themselves. **A task can only be assigned to a member of its project's team**: another team's user, or one with no team, is `400 {"error": "assignee_id must belong to the project's team"}` for everyone including admins, on create and update (the rule applies when the assignee is set, so a task that already has an outside assignee can still be edited, and `null` always unassigns).

### Rate limits

Two budgets. A request **without** a valid access token is counted per client IP against `RATELIMIT_DEFAULT` (default `200 per day;50 per hour`). A request **with** one is counted per user against `RATELIMIT_PER_USER` (default `1000 per hour`, a starting value, not a measured one), whatever address it comes from: two people behind one shared address no longer spend each other's budget, and one user cannot multiply their budget by changing address. Only a token with a valid signature, not expired, of the access type counts as a user; a forged, expired or refresh token is limited as anonymous, so nobody can mint their own rate-limit keys. Routes with their own limit (`login` 10/min, `register` 5/hour, the password-reset and verify-email routes 5 or 10/hour as described above) keep it, per user when there is one and otherwise per IP. The operational endpoints are exempt. Both variables take Flask-Limiter syntax, several limits separated by `;` (`100 per minute;2000 per hour`); an invalid value stops startup. **Change from earlier builds:** authenticated requests used to share the per-IP 50-per-hour budget; behind a shared address, set `RATELIMIT_DEFAULT` for anonymous traffic and `TRUSTED_PROXY_COUNT` so client addresses are real.

### Reverse proxy / ingress requirements

- The app is served by gunicorn on plain HTTP, port `5000`. Terminate TLS at the proxy.
- **Request ID (Current):** every response carries `X-Request-ID`. The app keeps an incoming `X-Request-ID` if it is 1 to 64 characters from `A-Z a-z 0-9 . _ -`, and otherwise generates a 32-character hex ID, so a proxy or client can supply its own trace ID. The ID appears on each log line of that request and in `audit_logs.request_id`. When tracing is on (`OTEL_EXPORTER_OTLP_ENDPOINT`), the active OpenTelemetry trace ID is also on the JSON log lines and in `audit_logs.trace_id`, so a row or a line can be joined to its trace. **Propagated to Celery tasks (Current):** the request ID travels as a message header when a task is queued and is adopted for the task's run, so a queued task's log lines, and any task it queues in turn, carry the request ID of whatever HTTP request started it. A forged or malformed header is rejected by the same rule as an inbound HTTP header (no ID adopted, one is not invented). When tracing is on, the HTTP span, the publish span and the task's run span are linked into one trace, so a task's trace ID also joins back to the request that queued it.
- **Client IP (Current):** rate limiting and the audit log use `request.remote_addr`. By default forwarded headers are ignored, so behind a proxy every client appears as the proxy's address and rate limits are shared across all users. Set `TRUSTED_PROXY_COUNT` to the number of proxies you control in front of the app (for example `1` for a single ingress); the app then takes the client address from `X-Forwarded-For` counting that many hops from the right, and honours `X-Forwarded-Proto` and `X-Forwarded-Host` the same way. Anything a client put to the left of your proxies is ignored. Too high a value lets a client choose its own address; `X-Forwarded-Prefix` is never trusted.
- Request timeout: gunicorn's `GUNICORN_TIMEOUT`, 120 s by default. Set proxy timeouts ≥ this.
- The app rejects request bodies over `MAX_CONTENT_LENGTH` (1 MiB by default) with `413`; also set a body limit at the proxy so oversized uploads are refused before they reach the app. The attachment upload route sets its own, higher limit: 25 MiB of file plus 8 KiB of multipart overhead, so a request that size must not be cut off at the proxy either (a file over 25 MiB gets the route's own `400`).
- CORS is enforced by the app via `CORS_ORIGINS`; do not add a permissive CORS layer at the proxy.

## 5. Container contract

| Item | Value |
| --- | --- |
| Base | `gcr.io/distroless/python3-debian13:nonroot (Python 3.13)` (no shell, no package manager, no curl) |
| User | uid/gid `65532` (non-root) |
| API port | `5000` |
| Entrypoint | The distroless Python interpreter. **A command override must start with `-m <module>` or a script path, never `python`.** |
| Default API command | `-m gunicorn --chdir src -c /app/gunicorn.conf.py wsgi:app` |
| Default worker command | `/entrypoint_worker.py celery -A src.celery_worker:celery worker --loglevel=info --concurrency=2` |
| Beat command (worker image, command override) | `/entrypoint_worker.py celery -A src.celery_worker:celery beat --loglevel=info`. Verified: it starts in the built `Dockerfile.worker` image. |
| Beat schedule | Six jobs (`src/extensions.py`'s `beat_schedule`): `send-due-soon-digest` (daily, 08:00 UTC, F3), `flag-overdue-tasks` (daily, 08:15 UTC, F3), `purge-old-notifications` (daily, 03:00 UTC, F3), `cleanup-stale-attachment-scans` (every 15 min, F3), `refresh-workload-analytics` (every 10 min, G5, refreshes both the workload and cycle-time caches) and `retry-pending-deletions` (every 15 min): when an attachment, a task or an infected upload is deleted and object storage fails to remove the file, the key is recorded in the `pending_deletions` table and this job retries it after 15 minutes, 30 minutes, an hour and so on (at most 12 hours apart); after 12 attempts the row stays, and every run logs `pending deletion ... gave up` with the key so an operator can remove the object by hand and delete the row. All six are safe to run more than once (each is a fresh query against current state, not a delta), so a missed or doubled tick from a beat restart is not a correctness problem. |
| Beat state file | `celerybeat-schedule.db`, written to the working directory `/app` by default (owned by uid `65532`, writable). It can be moved: `--schedule /tmp/celerybeat-schedule` (Celery adds the `.db`) was verified under a read-only root filesystem with a `/tmp` tmpfs, and the file appeared as `/tmp/celerybeat-schedule.db`. Losing it loses only "when was each job last due" bookkeeping — the next tick after a restart may run a job again shortly after its last real run, which the jobs above tolerate. |
| Signals | `SIGTERM` for shutdown; see "Shutdown behaviour" below |
| Logs | stdout/stderr. `LOG_FORMAT=text` (default): plain text, each line carrying the request ID as `[<id>]` (`-` outside a request). `LOG_FORMAT=json`: one object per line with `timestamp`, `level`, `logger`, `message`, and `request_id`, `trace_id`, `span_id`, `task_id`, `task_name` and `exception` when they apply. A newline in a message is escaped, so it cannot split a record. |

The image `CMD` starts gunicorn with `-c /app/gunicorn.conf.py`, which binds `0.0.0.0:5000`, uses the `gthread` worker class, and reads the four settings below from the environment (defaults are the values the image always shipped with). The image has no shell, so the `CMD` itself cannot expand variables. An invalid value stops the boot; `gunicorn.conf.py` reports every bad value it owns at once, but gunicorn itself rejects a non-integer `WEB_CONCURRENCY` first, with its own message. A consumer that overrides the command with explicit gunicorn flags keeps working, but then bypasses these variables.

**Read-only root filesystem (verified).** api, worker and beat all run with `docker run --read-only` (Compose: `read_only: true`) when `/tmp` is a writable tmpfs (Kubernetes: `readOnlyRootFilesystem: true` plus an `emptyDir` on `/tmp`). Re-checked for K2 with the built images against real Postgres and Redis, with the secrets mounted as files, `ENV=production`, `LOG_FORMAT=json` and `DB_SSLMODE=disable`: (that run predates the production refusal of `DB_SSLMODE=disable`; repeating it with `ENV=production` needs a Postgres with TLS) the api answered `/live`, `/ready`, `/health` and `/metrics` with `200`; the worker ran `init_db` through its entrypoint and reached `ready`; beat started with its schedule in `/tmp`. If `STORAGE_BACKEND=local` (the default) the storage directory, `STORAGE_LOCAL_ROOT`, must also be a writable volume; the `s3` backend writes nothing locally. What writes to disk: the api's Prometheus metric files (under `/tmp`, see `PROMETHEUS_MULTIPROC_DIR`) and, for beat, its schedule file, which **must** be moved off `/app` with `--schedule /tmp/celerybeat-schedule` (without it beat exits with `OSError: [Errno 30] Read-only file system: 'celerybeat-schedule'`). The worker writes nothing. Bytecode is not written (`PYTHONDONTWRITEBYTECODE=1`). Without a writable `/tmp` the api's metrics do not work.

**Probes for worker and beat.** `Dockerfile.worker` declares no `EXPOSE` and no `HEALTHCHECK`, and neither process serves an HTTP endpoint. The images have no shell, so a probe can only be a command that runs an executable present in the image. Measured in the built worker image against a real Redis: `python3 -m celery -A src.celery_worker:celery inspect ping --timeout 5 -d celery@<hostname>` exits `0` when the worker answers (about 1.3 s, because it boots the app each time) and exits `69` when the worker does not answer or the broker is unreachable. Because it fails during a Redis outage it must **not** be a liveness probe (that would restart every worker whenever Redis blips); use it, if at all, as a readiness or startup check with a long period. The worker's hostname is the container's, so the probe needs it. Beat has no equivalent: it answers no ping, and no command was found that shows a hung beat (the state file is now touched roughly every 15 minutes by `cleanup-stale-attachment-scans`, the schedule's most frequent job, but a stale mtime alone doesn't distinguish "hung" from "the next job just isn't due yet"). A crashed worker or beat exits, and the orchestrator's restart policy handles that; no liveness probe is needed for it.

**Database connections.** Each process holds up to `DB_POOL_SIZE + DB_MAX_OVERFLOW` connections. The api runs `WEB_CONCURRENCY` gunicorn processes, 2 by default (their `GUNICORN_THREADS` threads share a process's pool; keep threads at or below `DB_POOL_SIZE + DB_MAX_OVERFLOW`) and the worker runs 2 Celery child processes, so with the defaults one api replica can open up to 30 and one worker replica up to 30. Keep replicas x processes x (`DB_POOL_SIZE + DB_MAX_OVERFLOW`) under the database's `max_connections`, or put a pooler in front. Invalid values stop startup, all reported at once. The settings do not apply to SQLite.

**Sizing.** These are single observations, not recommendations, taken on Docker Desktop with no container limits, one local Postgres and Redis, the default settings (api: 2 gunicorn workers x 2 threads). Idle: api about 162 MiB, worker about 145 MiB, beat about 81 MiB, each near 0% CPU. api under 1500 authenticated `GET /api/v1/projects` requests, 8 in parallel: about 47 requests per second, peak 164 MiB and about 43% of one core. Worker running 300 `send_daily_digest` tasks (a query plus a log line per user, 4 users), 2 child processes: all 300 succeeded in a few seconds, peak 170 MiB and about 109% of one core. Those tasks only query and log; the email delivery, attachment scanning and scheduled jobs added since were not measured, so the worker figures say little about production. The images set no limits.

### One-shot tasks

Run to completion, then exit. Override the container command:

| Task | Command | When |
| --- | --- | --- |
| Initialise | `-m src.init_db` | Before the first start and on every release. Idempotent. Creates the app DB role, applies migrations, optionally seeds. |
| Smoke test | `-m src.smoke_test` | After a deploy, against the new version. |
| Queue-depth check | `-m src.queue_depth_check` | Before cutting over blue/green: verifies the target worker is consuming and the old queue is drained. |

#### Inputs and exit codes

**`-m src.smoke_test`**

- Inputs: `SMOKE_TEST_TARGET_URL` (base URL of the API to check; `https` unless the host is loopback or private), and `SMOKE_USER` and `SMOKE_PASSWORD` for a dedicated probe account. The seed admin is never used. Redirects are not followed, so the password is never re-sent to another host. `init_db` creates or updates the probe account (a developer) from the same two variables, so set them on the `init_db` task too.
- Checks, in order, with a 5 s timeout per request: `GET /health` must return 200; `POST /api/v1/auth/login` as `admin` must return 200 with an `access_token`.
- Exit `0` if both pass. Exit `1` if either input is unset, `/health` is not 200, the login fails, or the request errors or times out.
- Side effect: each successful login writes one `login` row to `audit_logs`, even though the module's own docstring calls the login read-only.

**`-m src.queue_depth_check`**

- Inputs: `CELERY_BROKER_URL` and `CELERY_TASK_QUEUE`. The queue is the one being checked, that is, the queue whose worker is being retired.
- Exit `0` only when the queue's Redis lists (the base list and every priority list) are empty **and** every worker consuming that queue answered the inspect request and reports no reserved or active task routed to it.
- Exit `1` if either input is unset, the broker cannot be queried, the queue is not empty, a task is in flight, or no worker consuming that queue replied to the inspect request. The last case fails closed ("cannot confirm"), so running this after that queue's worker has already stopped exits `1`.
- A worker finishing a task makes it exit `1` temporarily, so callers are expected to retry or poll.

**`-m src.init_db`**: inputs are in the "Database initialisation" table above.

### Shutdown behaviour

Facts from the installed library versions (gunicorn 26.2.0, Celery 5.6.3) and the code. Nothing here sets a termination deadline for you.

- **api (gunicorn).** `SIGTERM` to the gunicorn master starts a graceful stop: it closes its listening sockets, sends `SIGTERM` to the workers, waits up to `graceful_timeout`, then sends `SIGKILL` to any worker still running. `graceful_timeout` is `GUNICORN_GRACEFUL_TIMEOUT` (30 s by default). `GUNICORN_TIMEOUT` (120 s by default) is the worker's request timeout, a separate setting. `SIGINT` and `SIGQUIT` start a quick shutdown instead.
- **worker (Celery).** `entrypoint_worker.py` replaces itself with the Celery process (`os.execv`), so Celery is the container's main process and receives `SIGTERM` directly. `SIGTERM` starts Celery's warm shutdown: **verified in the built worker image** with a 15 s task running, the worker logged `Warm shutdown`, let the task finish, and exited `0`. Set the orchestrator's termination grace period longer than your longest task (the hard time limit, 60 s by default). If the environment variable `REMAP_SIGTERM` is set to `SIGQUIT`, `SIGTERM` becomes a cold shutdown instead.
- **Acknowledgement (Current).** The app sets `task_acks_late` and `task_reject_on_worker_lost`, so a message is acknowledged after the task finishes and goes back on the queue if the process running it dies. Delivery is therefore **at least once**: a task can run twice, and tasks must be idempotent (today's tasks only log). Verified against a real Redis with the built worker image: killing a pool child mid-task (`SIGKILL`) re-ran the task in a new child and it completed. Killing the **whole worker container** with `SIGKILL` mid-task re-ran it on a fresh worker only after the visibility timeout (about 93 s with `CELERY_VISIBILITY_TIMEOUT=60`); at the default of 3600 s that is up to an hour. Prefetch is 1 by default, so a worker holds at most one unstarted task per process.
- **beat.** `SIGTERM` and `SIGINT` save the schedule and exit. Verified in the built image: exit code `0` after `SIGTERM`.

### Migrations

- Alembic via Flask-Migrate, in `migrations/`. Applied by `-m src.init_db`.
- **Who runs them.** With `DB_APP_USER` set, `init_db` runs Alembic as `DB_MASTER_USER` (the master user owns the tables) and the app role gets only data access. Tables an earlier deployment created as the app role are handed to the master user the first time (`ALTER ... OWNER TO`); if the master user may not take them (it is neither a superuser nor a member of the app role) `init_db` stops and names the table. The app role's password is set with a pre-hashed `ALTER ROLE`, so the clear text never appears in a statement the server logs.
- On PostgreSQL the upgrade and the seeding each run under a session advisory lock, so two initialisers started together are safe (for example a worker's start-up init and a pipeline's one-off `-m src.init_db`): the second waits, then finds the schema at head and the users present, and both exit `0`. Verified with two concurrent processes against a real Postgres.
- **Current behaviour:** the worker entrypoint also runs `init_db` on start when `DB_MASTER_USER`/`DB_MASTER_PASSWORD` are present, unless `SKIP_INIT_DB=true`. A Kubernetes consumer (such as Kubeforge) should run a single pre-release Job and set `SKIP_INIT_DB=true` on workers and beat, so pods never need master DB credentials.
- Migration `e7a3b1c94d05` lowercases every existing username and email and adds the case-insensitive unique indexes. If two existing users differ only by letter case it **stops before changing anything** and reports the user ids (not the addresses); rename or remove one of each pair and run it again. Old and new app versions can run together during the rollout: the new code already reads case-insensitively, and an old instance that registers a mixed-case name after the indexes exist gets its usual `409`. Downgrading drops the indexes but cannot restore the original case.
- Migration `d8a1f3c5b7e2` adds database constraints: `CHECK` that `users.username` and `users.email` are lowercase, `CHECK` that `time_entries.minutes` is 1 to 1440 (both on PostgreSQL), a unique index on `lower(teams.name)`, and `ON DELETE CASCADE` on both foreign keys of `task_watchers`. It stops before changing anything, naming ids, if two team names differ only by case or a time entry is out of range. A team name that differs from another only by case is now `409` on create and update.
- Migration `e5b3d7a91c24` adds the `pending_deletions` table (stored objects whose removal failed, see the beat schedule). A database error that PostgreSQL resolves by aborting a transaction (a deadlock, for example two requests that make each other the parent task) is answered `409 {"error": "The change conflicted with a concurrent one; retry the request"}` with `Retry-After: 1`; nothing was written.
- Migrations are forward-only. Deploy schema changes compatible with the previous app version (expand, then contract) if you roll back or run blue/green. A downgrade drops tables and data (the first migrations' downgrades remove whole tables): **never run one on a database that holds data; restore from a backup instead** (RUNBOOK).

## 6. Deployment recipes

### Kubernetes (consumer guidance)

This repo ships images only; the chart and cluster configuration are owned by [Kubeforge](https://github.com/harshit-kandhwey/Kubeforge). What this contract requires of any Kubernetes deployment:

- Three workloads: `api`, `worker`, `beat` (beat: `replicas: 1`, `strategy: Recreate`).
- A one-shot Job (for example a Helm pre-install/pre-upgrade hook) running `-m src.init_db`.
- Workers and beat: `SKIP_INIT_DB=true`.
- `api`: readiness `GET /ready` on `5000`; liveness `GET /live`; a startup probe allowing ~60s.
- Run as uid `65532`, `runAsNonRoot`, drop all capabilities, `seccompProfile: RuntimeDefault`.
- A `PodDisruptionBudget` on `api` and `worker`, and a `preStop` sleep of a few seconds.
- Scale workers on Celery queue length (e.g. KEDA Redis scaler on the `CELERY_TASK_QUEUE` list).
- Ingress: TLS at the controller, proxy timeouts ≥ 120s, no CORS at the proxy.
- A change to this contract lands in this repo and in every consumer together.

### docker-compose / VM / on-prem

Run `api`, `worker`, `beat`, Postgres and Redis. The repo's root `docker-compose.yml` is a development file (dev secrets, no bind mount). It runs `-m src.init_db` in a one-shot `init` service that the api, worker and beat wait for, and sets `SKIP_INIT_DB=true` on the worker and beat. It also brings up MinIO (`STORAGE_BACKEND=s3`) and MailHog (`EMAIL_BACKEND=smtp`), so the storage and email adapters run against real S3-compatible and SMTP services locally instead of the `local`/`console` defaults; `api` and `worker` wait on both, `beat` does not (it neither stores files nor sends email). Hardened production compose definitions are the consumer's to supply; this repo keeps only the development file.

### Task retries and dead letters

- A task that fails on a fault that can clear on its own (a database `OperationalError` or `InterfaceError`, a Redis connection or timeout error, `ConnectionError`, `TimeoutError`) is retried up to 5 times with exponential backoff (capped at 600 s) and jitter. Any other exception is treated as a bug and fails at once.
- A task that fails for good (retries used up, a non-retryable error, or a time limit) is logged at `ERROR` and appended as JSON (`task`, `id`, `args`, `error`, `failed_at`) to the Redis list `dead_letter:<CELERY_TASK_QUEUE>`, newest first, capped at 1000 entries. Redis has no dead-letter queue of its own, so nothing replays these automatically: monitor the list length and inspect or replay by hand. `args` holds only the task's integer arguments (ids) and `error` the exception class with the first 200 characters of its message; keyword and text arguments are not stored. Recording never raises, so a Redis failure cannot hide the task's own failure.
- The API queues a task only after the database change it belongs to has been committed, so a worker never sees a task or assignee that is not saved yet, and a change that fails to save queues nothing. If the broker is down at that moment the failure is logged (`Could not queue ...`) and the request still succeeds; the notification is not retried. The assignment email re-reads the task and skips (logs, returns nothing) when the task has since been assigned to someone else.
- A worker registers its tasks at start-up (`src.tasks.email_tasks`). Before this was fixed the API imported tasks lazily inside view functions, so a worker registered none and discarded every message it received as an unregistered task.
- Beat must run as a single instance (`replicas: 1`, `strategy: Recreate` on Kubernetes). Two beat processes publish every scheduled task twice; the app does not detect this.
- **Circuit breakers** on the SMTP, S3 and webhook adapters (`CIRCUIT_BREAKER_FAILURE_THRESHOLD`/`CIRCUIT_BREAKER_OPEN_SECONDS`, §3): after that many consecutive failures, further calls to that adapter fail fast for the configured cooldown instead of each paying a full connect/read timeout (up to 60s for the S3 SDK, blocking a request thread on the synchronous attachment upload/download path; up to 10s for SMTP; 5s for the webhook). State is in Redis, shared across every api/worker process; a webhook 4xx (a bad payload, not a dead endpoint) never counts toward opening it. Not exposed as its own metric today — an open breaker still surfaces as the usual `502` (storage, on the request path) or as a retried/dead-lettered task (email, webhook, via the mechanism above).

### Workers of different versions on one queue

A task is published under its name with its arguments, and any worker consuming the queue may run it. If workers of two app versions consume the same queue, a task published by one version can be executed by the other, which may not know that task or its argument shape. The app addresses this only through `CELERY_TASK_QUEUE` (each deployment publishes to, and its worker consumes, one named queue); nothing in the app prevents two versions from sharing a queue name. Any update mechanism that runs old and new workers at the same time carries this risk.

### Blue/green or canary

Give each slot its own `CELERY_TASK_QUEUE`. Each slot's worker is then the only consumer of its own queue, so a task published by version N is never executed by version N-1. Run `-m src.queue_depth_check` to confirm the target slot's worker is consuming and its queue is drained before switching traffic.

## 7. Observability

- **Metrics** (`/metrics`): `app_requests_total{method,endpoint,status}`, `app_request_latency_seconds{endpoint}`. **Aggregated across gunicorn's worker processes** (Prometheus multiprocess mode): each worker writes to files under `PROMETHEUS_MULTIPROC_DIR` (default `<tmp>/nexusdeploy-prometheus`, wiped when gunicorn starts) and a scrape sums them, so every scrape sees all workers' counts. Verified in the built image with 2 workers: after 40 requests every scrape reported 40. The directory must be writable, so a read-only root filesystem needs a writable `/tmp` (or set `PROMETHEUS_MULTIPROC_DIR` to a writable path). Only the api exposes these metrics; the worker and beat do not.
- **Queue-depth metrics (Current):** `/metrics` (and the internal `METRICS_PORT`, if set) also carries `celery_queue_metrics_up{queue}` (1 normally, 0 when the broker cannot be reached), `celery_queue_length{queue}` (messages waiting across all priority levels of `CELERY_TASK_QUEUE`) and `celery_dead_letter_length{queue}` (entries in that queue's `dead_letter:<queue>` Redis list, §6). These are read live from Redis at scrape time via a custom collector, not accumulated in-process, so they are correct without multiprocess aggregation and reflect the broker's actual state even right after a gunicorn restart. A consumer's autoscaler (for example a KEDA Prometheus trigger) or alert should scale or page on `celery_queue_length` and treat `celery_queue_metrics_up == 0` as "cannot see the broker", not as "queue is empty".
- **Tracing:** set `OTEL_EXPORTER_OTLP_ENDPOINT` (OTLP/HTTP). Flask, SQLAlchemy, Redis and Celery are instrumented. It is identical for api, worker and beat.
- **Logs:** stdout. Passwords in DB/Redis URLs are redacted where the app logs them.
- **Audit trail:** the `audit_logs` table, including failed logins.

### JWT signing-key rotation

Every token this app issues carries a `kid` header naming the key that signed it (`JWT_SECRET_KEY_ID`, default `primary`). To rotate `JWT_SECRET_KEY` without forcing every user to log in again:

1. Deploy with the old key moved into `JWT_RETIRED_SIGNING_KEYS` under its own `kid` (`old-kid=old-secret-value`), and a new `JWT_SECRET_KEY` / `JWT_SECRET_KEY_ID` pair. New tokens are signed with the new key; tokens already issued under the old key still verify, since their `kid` resolves to the retired entry.
2. Once every token signed with the old key has expired — at most `JWT_REFRESH_TOKEN_EXPIRES_SECONDS` later, the longest-lived token type — remove the old key from `JWT_RETIRED_SIGNING_KEYS` entirely. A token whose `kid` is not `JWT_SECRET_KEY_ID` or in `JWT_RETIRED_SIGNING_KEYS` fails verification the same way a token signed with any wrong key would.

`JWT_RETIRED_SIGNING_KEYS` entries are validated the same way `SECRET_KEY`/`JWT_SECRET_KEY` are in production (not a placeholder, at least 32 characters, not too predictable); every problem is reported in one startup error, same as the rest of this app's fail-fast secret checks.

## 8. Security expectations of the platform

- Provide `SECRET_KEY`/`JWT_SECRET_KEY` from a secret store, unique per environment. Rotating `SECRET_KEY` invalidates all sessions; rotating `JWT_SECRET_KEY` does not have to — see "JWT signing-key rotation" above (§7).
- Give the app the **least-privilege** DB role (`DB_APP_USER`); keep master credentials out of long-running pods.
- Restrict network access: only the ingress reaches `api:5000`; only app pods reach Postgres and Redis. Redis must require AUTH/TLS outside a trusted network (use `rediss://`).
- **Keep `/metrics` off the public internet.** It is unauthenticated. Either restrict it with a network policy or proxy rule on port 5000, or set `METRICS_PORT` (for example `9100`): the gunicorn master then serves the aggregated metrics on that port only, and `/metrics` on port 5000 returns `404`. The port must be 1024 to 65535 and not 5000, and must be exposed and scraped by your monitoring. Default unset, so existing scrapers of port 5000 keep working.
- Leave `ENABLE_SWAGGER` off in production unless deliberately exposed.
- A holder revokes their own API keys (`DELETE /api-keys/{id}`) when a key is no longer needed. A key expires after `API_KEY_DEFAULT_DAYS` (default 90; ask for less with `expires_in_days`, at most `API_KEY_MAX_DAYS`, default 365) and stops working when its owner changes their password or is deactivated. A user may hold `API_KEY_MAX_ACTIVE` (default 10) active keys at once. `last_used_at` is refreshed at most once every 5 minutes, so it can be up to 5 minutes behind. Nothing rotates a key for you: issue a new one before the old one expires.

## 9. Compatibility and change policy

- API is versioned under `/api/v1`. Breaking changes will go to `/api/v2`.
- Additions to this contract (new env vars, new endpoints) are backwards compatible; removals or renames are called out in release notes and here.
- Pin to an image tag or digest, not `latest`.
