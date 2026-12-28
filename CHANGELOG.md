# Changelog

All notable changes to this project are documented in this file. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning follows [Semantic Versioning](https://semver.org/) (see [Versioning](#versioning) below).

## [Unreleased]

## [0.4.0] - 2026-12-28

**Upgrading from 0.3:** no database migration and no new or changed settings. Task and project `ETag` values change, and `If-Match` on them can now answer `412` in more cases; see _Changed_.

### Added

- `PUT` and `DELETE /time-entries/{id}` accept an optional `If-Match` (`412` on a mismatch). The tag comes from the `etag` field of each item of `GET /tasks/{id}/time-entries`, or the `ETag` header that creating or updating an entry now returns. Requests without the header behave as before.

### Fixed

- A browser on an origin listed in `CORS_ORIGINS` can read the `ETag` response header (`Access-Control-Expose-Headers`), so it can send `If-Match`.
- The `ETag` of a task or project now changes when a returned value that comes from another record changes. It stayed the same before, so a cache could keep an old body and `If-Match` accepted a tag read before the change.

### Changed

- `PUT /tasks/{id}` and `PUT /projects/{id}` with `If-Match` can now answer `412` because something other than the record itself changed: for a task a comment, attachment, watcher, subtask or time entry, or a renamed project, creator or assignee; for a project its `task_count` or team name. Read it again and retry with the new `ETag`. Tags issued before the upgrade no longer match.
- The tests run in parallel (`pytest-xdist`) in CI and in the pre-push hook. Each worker has its own Redis database and, on PostgreSQL, its own database. Install `requirements-dev.txt` again: the pre-push hook needs the new package.

## [0.3.0] - 2026-12-28

**Upgrading from 0.2:** no database migration and no new or changed settings. Two changes in how API-key requests are handled are listed under _Changed_.

### Added

- `GET /teams/{id}` and `GET /users/{id}` return a strong `ETag`, and `PUT` on either accepts an optional `If-Match` (`412` on a mismatch). Requests without the header behave as before.
- **Write-scoped API keys.** `POST /api-keys` accepts `"scope": "write"` (the default stays `read`). A write key can do what a read key can, and also `POST /tasks`, `PUT /tasks/{id}`, `POST /tasks/{id}/comments` and `POST /tasks/{id}/time-entries`, within its owner's role and team. It cannot delete anything or reach any other route. Audit rows written by a key name it in `changes.api_key_id`.
- Time entries can be corrected and removed: `PUT /time-entries/{id}` (`minutes`, `note`) and `DELETE /time-entries/{id}`, for the entry's author or a manager/admin, in both cases only with access to the task. The old and new values are written to `audit_logs`; erasing the entry's author removes the note text from those rows.

### Changed

- A valid API key is rate limited as its owner (`RATELIMIT_PER_USER`, one budget with the owner's access tokens), including existing read keys, instead of by client address under `RATELIMIT_DEFAULT`.
- The four routes a write key can use now read `X-Api-Key`: a request to one of them that sends both a JWT and a key is handled as the key's. With a read key it is `403`, and with an unknown or ended key `401`, where the header was ignored before.
- The `schemathesis` CI job now blocks: a server error or a response the OpenAPI description does not list fails CI. It does not check that requests fitting the description are accepted, or that requests outside it are refused.
- CI also runs the tests on PostgreSQL 17, alongside 15.

### Fixed

- The OpenAPI description now lists the eleven routes it left out, and the `401`, `404` and `422` answers of the routes that give them, along with several `400` and `409` answers that were missing.

## [0.2.1] - 2026-12-27

### Fixed

- A startup error about `JWT_RETIRED_SIGNING_KEYS` names the entry by its position instead of its `kid`. A swapped or malformed pair put the secret in the `kid` position, so it was written to the log. If that happened to you, rotate that key.

## [0.2.0] - 2026-12-26

Everything since `v0.1.0`.

**Upgrading from 0.1.0 is a breaking change.** Before deploying, read these entries under _Changed_ and [docs/INTEGRATION.md](docs/INTEGRATION.md):

- Production startup refuses settings that 0.1.0 accepted: the database needs TLS, and SMTP email, a ClamAV scanner and an internal metrics port are required.
- API responses and flows changed: two-step registration, `404` for another team's record, a smaller user object on tasks and comments, a 12-character password minimum and a new webhook signature.
- The database migrations run as the master user and are restore-only: take a backup first.

### Added

- Full-text/substring search across tasks and projects (`GET /search`).
- One outbound webhook on task assignment, HMAC-signed, retried with backoff, dead-lettered on permanent failure.
- Task export (CSV/JSON) and CSV import with row-level error reporting.
- Task depth: labels, single-level subtasks, a status workflow (enforced transitions, not an arbitrary jump), time tracking, team archive, an activity feed from the audit log (including comments and attachments), watchers, and `@mention` notifications in comments.
- Analytics per team: workload, cycle time, and a burndown series — all cached and refreshed on a schedule, with a live fallback on a cache miss.
- Idempotency keys on `POST /tasks` and `POST /projects`; strong `ETag`/`If-Match` on task and project reads/updates; scoped, revocable API keys (`X-Api-Key`, read-only) on two routes.
- A uniform `error` field on every error response, including flask-jwt-extended's own JWT-failure responses (which keep their original `msg` field too, for compatibility).
- Opt-in cursor pagination (`?cursor=`) on every list endpoint, alongside the existing `page`/`per_page`.
- A `schemathesis` CI job that fuzzes the app against its own OpenAPI spec (report-only for now — see the comment on the job in `ci.yml` for the two systemic spec-accuracy gaps it found).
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

- **Production startup refusals (contract change, both infra repos):** `DATABASE_URL` must carry `sslmode=require`, `verify-ca` or `verify-full` (or `DB_SSLMODE` must supply one); a missing `sslmode`, `prefer`, `allow` and `disable` are refused, and the mode is now enforced on the application's engine. `METRICS_BIND` is required when `METRICS_PORT` is set (outside production the default stays `0.0.0.0`). `redis://` URLs to a non-private host, `SCAN_BACKEND=clamav` with a non-private `CLAMAV_HOST`, and `SMTP_USE_TLS=false` with a non-private `SMTP_HOST` are refused; "private" is judged from the host text (loopback, RFC 1918, link-local, ULA, `localhost`, dotless names and `.internal`, `.local`, `.localdomain`, `.lan`, `.svc`, `.home.arpa`).
- `/ready` caches its answer, a `503` included, for `READY_CACHE_SECONDS` (default 5, `0` disables). In development an unset `SECRET_KEY` or `JWT_SECRET_KEY` is a random per-process key instead of a public literal. `JWT_RETIRED_SIGNING_KEYS` can be supplied as `JWT_RETIRED_SIGNING_KEYS_FILE`.
- **Response shape (breaking for clients that read other users' details):** `creator`, `assignee`, a time entry's `user` and the watcher entries on tasks now carry `{id, username, full_name}` only (no email, role, team or timestamps); a user's full profile is returned only for their own record.
- **`/health` and `/` no longer return `version` or `environment`.** Probes and dashboards that read those fields must stop; this repo's `healthcheck.py` and smoke test do not.
- The minimum length of a new password is 12 (`MIN_PASSWORD_LENGTH`, was 8) on registration confirmation, reset confirmation and change. Login is unaffected, so existing shorter passwords keep working until changed.
- Every response carries `X-Content-Type-Options: nosniff`; responses under `/api/` also carry `Cache-Control: no-store`.
- With `STORAGE_BACKEND=s3` the presigned download URL asks for `Content-Disposition: attachment` under the stored filename (ASCII fallback plus UTF-8 `filename*`), so a browser saves the file instead of rendering it. Task labels with control characters other than tab and newline are refused with 400. ADR 0007 now states the 404 (not 403) that the code has always returned for users and teams outside the caller's scope.
- **Build inputs:** `requirements.txt` and `requirements-dev.txt` are now hash-locked files generated from `requirements.in` and `requirements-dev.in` (every package, transitive ones included, with SHA-256 hashes), and both images install with `pip install --require-hashes`, so a package or file outside the lock fails the build. `python-dotenv` and `python-dateutil` are no longer direct requirements (nothing imported them). CI installs with `--require-hashes`, pins its lint tools to the pre-commit versions and the gitleaks image by digest, and `.dockerignore` keeps `docs/`, `scripts/`, `loadtest/`, `security-audit/` and `*.md` out of the build context. Regeneration steps are in CONTRIBUTING.md.
- Restructured `src/` into its documented target layout; split adapters (storage, email, scan) behind provider-neutral interfaces chosen by env var.
- Moved to Python 3.13 (distroless has no 3.12).
- Case-insensitive, lowercase-on-write identifiers (usernames, emails).

- **Production startup is stricter (consumers must set these):** it now refuses `EMAIL_BACKEND=console`, `SCAN_BACKEND=none`, an unset `METRICS_PORT`, `SMTP_USER` without `SMTP_USE_TLS`, and reset or verification link templates with the token in the query string. See `docs/INTEGRATION.md` §3.
- The post-promotion smoke test logs in as a dedicated probe account (`SMOKE_USER`, `SMOKE_PASSWORD`, created by `init_db`), not the seed admin; set both on the `init_db` and smoke-test tasks.
- The console email backend logs the body length, not the body. `FLASK_DEBUG` and `SQLALCHEMY_ECHO` default to off. `create_app` has no default config name. `src.run` listens on 127.0.0.1 and needs `ENV=development`.
- **Input hardening from the security audit:** `POST /auth/login` answers `400` (not `401`) for a `username` or `password` that holds a control character, a `username` over 80 characters or a `password` over 1,024; the failed-login audit row keeps the typed name only when it has the shape of a user name. `GET /search` answers `400` for a query with a control character. `GET /tasks` with an unknown `status` or `priority` is still an empty page. A request body nested hundreds of thousands deep is `400`, not `500`. A file name with a tab, CR or LF is `400` on upload; an import with a CSV cell over 131,072 characters is `400`. `erased-user-<n>` names and `@erased.invalid` addresses cannot be registered, and erasing an account whose placeholder is already taken answers `409`.
- **No existence oracle left on three paths:** `PUT /users/{id}` by a non-admin is `403` before the row is looked up; an assignee or a parent task that is missing, on another team or in another project gets one message each (`assignee_id must be an active member of the project's team`, `parent_task_id must be a task of the same project`), also in CSV import rows.
- A password-reset request mails an address at most once every ten minutes (a known or unknown address alike, still `202`). `app_requests_total` counts any method other than GET, HEAD, POST, PUT, PATCH, DELETE and OPTIONS as `OTHER`. The worker and beat entrypoint drops `DB_MASTER_USER` and `DB_MASTER_PASSWORD` (and their `_FILE` names) from the environment of the process it starts, after `init_db` has run.
- The OTLP endpoint is logged without its password; the smoke test accepts only `http://` and `https://` targets; a webhook reply that is cut short or malformed is retried like a connection failure; an unreadable idempotency record is treated as unseen; the unused `require_fields` and `paginate` helpers are removed.
- Default seed passwords apply only to a local database or with `ALLOW_DEFAULT_SEED=true`; `seed_demo` no longer prints its password. Uploads must match their declared type's leading bytes.

- **A record on another team now answers `404 Not found`, not `403 Access denied`**, the same response as for an id that does not exist, on every route that takes a project, task, comment, attachment, time-entry, watcher, notification, API-key, team or user id. Role checks (a developer on a manager route) stay `403`. Clients that distinguished the two must treat both as not found. Creating in another team's project or team is unchanged for now.

- Registration answers one `409 {"error": "Email or username is not available"}` whichever field is taken, instead of naming the email or the username. A client that showed the specific message should show this one.

- A password-reset request queues one `tasks.send_password_reset_email` for every address, with user id `0` when there is no active account (the task does nothing for `0`), so response time does not tell a registered address from another. A worker must accept id `0`.

- **`PUT /users/{id}` with `password` now needs `current_password` when you change your own** (`400` if missing or wrong). An admin setting another admin's password gets `403` and must use the reset email; an admin setting a non-admin's password is audited as `password_set`. Clients that change a password must send `current_password`.

- **API keys expire and follow their owner's sessions.** A new key expires after `API_KEY_DEFAULT_DAYS` (90) unless `expires_in_days` asks for less (max `API_KEY_MAX_DAYS`, 365), and stops working when its owner changes their password or is deactivated. Migration `c2e6a4b8f1d3` gives every live key 90 days from the migration and its owner's current token version, so existing integrations keep working for 90 days; tell their holders to issue replacements. A key written by an old instance during a rolling deploy has no expiry and is refused once its owner's token version is above 0.

- **A user may hold at most 10 active API keys** (`API_KEY_MAX_ACTIVE`); the next `POST /api-keys` answers `409` until one is revoked or expires. An integration that minted a key per run must reuse or revoke keys. `last_used_at` is now refreshed at most once every 5 minutes instead of on every request.

- **Erasing a user now also makes their password unusable and ends every token and API key they hold**, including when the account was already deactivated. Content they created is still kept under the erased identity, as before.

- **More mutations now write an audit row**: team create and update (old and new values), time entry create, user profile update (name, role, active, team and the notification preferences, old and new, never the password) and deactivation, and a task's `due_date` change (added to the task's `updated` row). `GET /projects/{id}/activity` and any consumer reading `audit_logs` will see the new `entity_type` values `team` and `time_entry` and the action `deactivated`.

- **Creating under an id you may not use now answers the same whether the id exists or not.** For a manager or developer, `POST /projects` with an unknown or another team's `team_id`, `POST /tasks` with an unknown or another team's `project_id`, and an import row with an unknown or another team's `project_id` all answer `403 Access denied` (a row error `Access denied` for an import), where an unknown id used to answer `400 ... does not exist`. An admin still gets the `400`.

- **Stricter input on list and text fields.** `page` above 10000 is `400` (use `cursor` to go deeper) instead of an overflow on PostgreSQL. Free-text fields (titles, names, descriptions, comments) refuse NUL and other control characters, keeping tab, newline and carriage return, with `400 ... must not contain control characters`. Integer ids and fields refuse non-ASCII digits, underscores and values outside a 64-bit integer with `400`.

- **Attachment storage keys no longer carry the client's filename.** The key uses a sanitised form (letters, digits, `.`, `_`, `-`, at most 100 characters), so a long or odd name no longer fails the upload with a 502. The name is still stored and returned as sent, but a filename with a control character or over 255 characters is now `400`. A request ID ending in a newline is no longer accepted as valid.

- **Email headers are safe against line breaks.** A subject with a newline or other control character (a task title can have one) is sent on one line with the control characters turned into spaces. A recipient with a control character is refused with `EmailError` rather than rewritten, and any other header the mail library rejects is also an `EmailError`, which the callers already log, instead of an unhandled `ValueError` that failed the task.

- **CSV export neutralises formulas behind leading whitespace too.** A cell is prefixed with `'` when it starts with `=`, `+`, `-` or `@` after any run of spaces, tabs or line breaks, not only when it starts with one directly.

- A task created with `status: done` (by `POST /tasks` or an import row) now gets `completed_at` at creation, so cycle-time analytics count it.

- **S3 download links last 5 minutes, not an hour**: `GET /attachments/{id}/download` redirects to a presigned URL that now expires after 300 seconds (it was 3600). A client must follow the redirect straight away rather than store the link. New optional `STORAGE_S3_SSE` (`AES256`, `aws:kms`, `aws:kms:dsse`) and `STORAGE_S3_KMS_KEY_ID` ask S3 to encrypt each upload; unset sends no header, and any other value stops startup.

- **Deleting a task now also removes its attachments' stored objects** (after the delete has committed). A storage failure is logged with the object key and does not fail the delete; the object's key is recorded in `pending_deletions` and removed by a beat task with a growing delay (see the retry entry below). Attachments deleted one at a time already behaved this way.

- **Attachment uploads are limited per user**: their attachments may total at most `ATTACHMENT_QUOTA_BYTES` (default 1 GiB; the next upload answers `413`) and they may upload `ATTACHMENT_UPLOADS_PER_HOUR` files an hour (default 60; `429`). A user who already holds more than the quota keeps what they have and cannot add more.

- Smaller Redis fixes: the circuit breaker's failure counter and its expiry are set in one transaction (a failed expiry could leave a counter that never reset), a failed idempotency write is now logged, a cached burndown snapshot of an unexpected shape is recomputed instead of causing a 500, and the unused `CacheService.invalidate_pattern` (it used the blocking `KEYS` command) is removed.

- **Dead-letter entries no longer carry task payloads.** The JSON in `dead_letter:<queue>` now has `task`, `id`, `args` (integer arguments only), `error` and `failed_at`: the `kwargs` key is gone, text arguments (a webhook task's title) are not stored, and `error` is the exception class plus the first 200 characters of its message on one line. The failure log line uses the same short form. A consumer reading `kwargs` from these entries must stop. The `scan_failed` audit row now records the error class in `reason`, not the backend's message.

- **The text log format escapes control characters in the message** (a newline becomes the two characters `\n`), so a user-controlled value can no longer end a line and forge another. Tracebacks keep their line breaks, and the JSON format already escaped them. **The due-soon and overdue digests are sent at most once per user per day**: a redelivered beat task no longer sends the same digest twice.

- **`/health` is rate limited per client address and its answer is cached for 5 seconds.** It was exempt from limits although it queries the database and Redis for any caller. The limit is `HEALTH_RATE_LIMIT` (default `60 per minute`; over it is `429`) and the reuse is `HEALTH_CACHE_SECONDS` (default 5, per process, 0 to turn off), so an outage can take up to 5 seconds to show on `/health`. A prober that checks more than once a second from one address, or many probers behind one proxy address, must raise the limit. `/live`, `/ready` and `/metrics` are unchanged.

- **Password-reset links last 30 minutes by default** (`PASSWORD_RESET_TTL_SECONDS` was 3600) and the reset token's password fingerprint is 32 hex characters instead of 16, so reset links already in inboxes stop working at upgrade. **A verification token now works once**: `POST /auth/verify-email/confirm` answers `400` for a token whose address is already verified, where it used to repeat harmlessly. A client that confirms on page load must treat that `400` after a success as already verified.

- **Login lockout is now per client address and username**, with a second, higher lock across all addresses. Five failures from one address lock only that address out of that name (`LOGIN_LOCKOUT_THRESHOLD`), so an attacker can no longer lock an account's owner out from elsewhere; `LOGIN_LOCKOUT_NAME_THRESHOLD` (new, default 25, 0 turns it off) failures for the same name from any addresses lock it for everyone, which still stops a guesser spreading attempts over many addresses. The Redis keys are new (`login_fail_ip:` and `login_lock_ip:` beside `login_fail:` and `login_lock:`), so counters in flight at upgrade start again.

- **The outbound webhook signature now covers a timestamp.** Each request carries `X-Webhook-Timestamp` (Unix seconds) and `X-Webhook-Signature` is the HMAC-SHA256 of `<timestamp>.<body>`, not of the body alone, so a receiver must verify the new string (and should reject old timestamps) or every signed delivery fails verification. In production `WEBHOOK_SECRET` is now required when `WEBHOOK_URL` is set, and `WEBHOOK_URL` must be `https` or `http` to a private or loopback host; otherwise startup stops. The worker's HTTP opener handles http and https only, so a `file://` or `ftp://` URL is refused.

- **The ClamAV reply is capped at 4096 bytes.** The worker used to read clamd's answer until the connection closed, so a misbehaving or hostile endpoint could stream unbounded data into memory; a longer reply is now a scan failure (the attachment ends in `error`, as for any scan failure). The docs now say clamd has no authentication or encryption and belongs on a private network.

- **Configuration is stricter (consumers must set these in production).** Startup now also refuses an unset `REDIS_URL`, `CELERY_BROKER_URL` or `CELERY_RESULT_BACKEND` (there is no `localhost` fallback), `DB_SSLMODE=disable` or `allow` (and a `sslmode=disable` or `allow` parameter in `DATABASE_URL`; `init_db` refuses too), `STORAGE_BACKEND=s3` without `STORAGE_S3_BUCKET` (the default bucket name exists only outside production), and a `SECRET_KEY`, `JWT_SECRET_KEY` or retired signing key with fewer than 12 distinct characters or a repeating block. A deployment that ran `init_db` with `DB_SSLMODE=disable` against a database without TLS must now give the database TLS.

- **A bad numeric setting stops startup by name instead of failing at import.** `SMTP_PORT`, `CLAMAV_PORT`, the circuit-breaker, digest, retention, scan-timeout, API-key, upload, `/health` cache and token-TTL settings are parsed once, with a range each, and every invalid value (and an unknown `STORAGE_S3_SSE`, an invalid `HEALTH_RATE_LIMIT`, or `API_KEY_DEFAULT_DAYS` above `API_KEY_MAX_DAYS`) is reported together. The testing config refuses `ENV=production`, and its database guard now needs a local host (`localhost`, a loopback address or a bare service name) and a name that starts or ends with `test`.

- **One version source.** `src/version.py` holds `0.1.0` (the package said `1.0.0` and `.env.example` set `VERSION=1.0.0`); an image build stamp still wins. An unstamped build reports `0.1.0` instead of `unknown`.

- **The app database role has no `CREATE` and no ownership; the migrations run as the master user.** `init_db` now runs Alembic with `DB_MASTER_USER` (so it needs those credentials on every run when `DB_APP_USER` is set), revokes `CREATE` on schema `public` from the app role and `PUBLIC`, and hands tables the app role owned from an earlier deployment to the master user (it stops and names the table if the master user may not take it). The app role's password is set with a pre-hashed `ALTER ROLE` instead of a clear-text `CREATE USER ... PASSWORD`, and statement logging is switched off for that session where the server allows it. See ADR 0008.
- **New migration `d8a1f3c5b7e2`**: `CHECK` constraints that `users.username` and `users.email` are lowercase and that `time_entries.minutes` is 1 to 1440 (PostgreSQL), a unique index on `lower(teams.name)` (a team name that differs only by case is now `409`), and `ON DELETE CASCADE` on both `task_watchers` foreign keys. It stops, naming ids, on data that would violate them. `migrations/env.py` no longer keeps the database password in the Alembic config, and RUNBOOK states that downgrades are restore-only.

- **List endpoints no longer cost a query per row.** `GET /tasks`, `/projects`, `/teams`, `/search`, a task's subtasks and the GDPR export count subtasks, comments, attachments, watchers, time entries, tasks per project and members per team with one grouped query each, and load the project, creator, assignee and team of the whole page at once; a page of 100 tasks needs the same handful of statements as a page of 3 (it used to need several hundred). Comment, time-entry, attachment and activity lists load their authors the same way. The response bodies are unchanged.

- **The live burndown is bounded.** `GET /analytics/burndown?days=` accepts at most 30 days (it was 90; `400` above), a window other than the cached default is limited per user (`BURNDOWN_LIVE_RATE_LIMIT`, default `20 per hour`, `429` over it), and the series is computed with two sorted lists and a binary search per day instead of scanning every task for every day.

- **A second request with the same `Idempotency-Key` while the first is still running is `409 {"error": "request in progress"}`** (it used to run again and could create the resource twice). The reservation lasts 60 seconds, and a `POST /tasks` or `POST /projects` that ends in a `4xx` or an error releases its key, so a client can correct the request and reuse the key (a corrected body with the same key used to be `409` for a day).

- **A deadlock is a retryable `409`, not a `500`.** Two requests that make each other the parent task no longer fail one of them with an internal error: PostgreSQL's deadlock and serialization aborts are answered `409` with `Retry-After: 1`. `POST /tasks` with a `parent_task_id` now locks the parent as `PUT` does, so a subtask can no longer be created under a task that is concurrently becoming a subtask itself (two levels of nesting).

- **Stored objects that could not be removed are retried.** Deleting an attachment or a task, or removing an infected upload, records the object key in the new `pending_deletions` table when storage fails (migration `e5b3d7a91c24`); the new beat job `retry-pending-deletions` (every 15 minutes) retries with a growing delay and, after 12 attempts, leaves the row and logs it on every run. The delete itself still succeeds for the client.

- **CSV export and import round-trip.** Export still prefixes a `'` to formula-like cells; import now removes exactly that prefix (only where export would have added it), so a title such as `=1+1` survives export then import, and a title that starts with a quote, such as `'=1`, is exported as `''=1`.

- **Registration is now two steps and the first reveals nothing.** `POST /auth/register` stores nothing and answers `202` for any well-formed request, whether or not the address or user name is in use (it was `201`, or `409` for a taken one, which told a caller who is registered). The address is emailed the next step: a link that creates the account, or a note that it already has an account or that the name is taken. `POST /auth/register/confirm {token, password}` creates the account with the password chosen then, already verified, and answers `201` with the user. A `password` sent to `/auth/register` is ignored; no verification email follows (the link already proved the address); at most one registration email goes to an address every 10 minutes. New setting `REGISTRATION_URL` (the page that finishes a registration; the same production rules as the other link templates); new Celery task `tasks.send_registration_email`. **Clients must call the confirmation step.**

### Fixed

- Upgrading a database from an earlier deployment on PostgreSQL 16 or later with a master that is not a superuser (RDS): `init_db` now grants itself the app role for the table hand-over. It took the admin-only membership PostgreSQL 16 gives a role's creator for a usable one, and stopped with `cannot take ownership`.
- Build: `setuptools` in `requirements-build.txt` moves to 84.1.0, fixing a path escape on Windows during legacy wheel installation.
- Dependencies: the OpenTelemetry packages move to 1.45.2 and 0.66b2, fixing CVE-2026-114603 and CVE-2026-126360 in `opentelemetry-api`, and `certifi` to 2026.11.20 (PYSEC-2026-4320).
- Registration email: the per-address ceiling and the per-name repeat check are one atomic Redis script (a request the ceiling rejects no longer leaves a repeat marker, and the counter always gets its expiry, so a crash cannot leave a stale count blocking an address), and the email names only the user name, never the requester-chosen display name (free text in mail from the application's own sender address).
- Pending object deletions: each key is recorded on its own (a savepoint per key), so a key another delete recorded first no longer discards a new key of the same batch.
- Pending object deletions: the retry claims its rows with a ten-minute lease in a short transaction and calls storage with no transaction or row lock open, so a storage outage no longer holds locks for minutes.
- A task label containing a tab, newline or carriage return is refused (a label is a short tag); free text is unchanged.
- The `host_is_private` docstring now states that link-local addresses count as private there (Redis, SMTP, clamd) and not for `plain_http_allowed`; a test pins the difference.
- Build and CI: both CI jobs that install the dev lock install the hashed `requirements-build.txt` first and use `--no-build-isolation`, as the images do; `pip` is pinned with hashes in that file and the Dockerfiles no longer run an unpinned `--upgrade pip`; the weekly pinned-images probe also covers the digest-pinned `FROM` lines of both Dockerfiles.
- `HTTPS://` and other upper-case URL schemes are accepted for `WEBHOOK_URL` and the account-link templates (the check was case-sensitive); plain `HTTP://` to a public host is still refused.
- Releasing an idempotency key is one atomic script, so a response another request finished in between is never removed.
- Pending object deletions: a key another delete recorded first is no longer logged as an error, two overlapping retry runs split the rows (`FOR UPDATE SKIP LOCKED`) instead of deleting the same objects twice, and the abandoned-record log names a bounded sample and the total.
- Counts attached by a list route cannot stay on an object after an error, and the zero counts of an unsaved object are a copy.
- Erasing an account that is already erased also scrubs audit rows that still held its name.
- A CSV import the parser rejects answers a fixed message (malformed quoting, or a cell larger than 131072 characters); the parser's own text is logged, not returned.
- Registration mail can no longer be used to impersonate a name to an address's owner: the email now states the user name and display name its link will create, with a warning to ignore the link if they are not the ones the reader chose, and the 10-minute throttle is per address and user name, so one requester cannot silence the owner's own request by registering first, with a ceiling of 3 registration emails per address per interval whatever the names. The request still answers `202` with the same body whichever branch runs.
- **`/health` no longer answers `429` to the container check.** Callers on a loopback address (`127.0.0.0/8`, `::1`) are exempt from `HEALTH_RATE_LIMIT`; before, co-located tasks on a shared limiter store shared the key `127.0.0.1`, and enough of them could exceed the limit and be replaced as unhealthy. Other addresses, private ranges included, are still limited. With `TRUSTED_PROXY_COUNT` larger than the real proxy chain a client can claim `127.0.0.1` and skip the limit (the 5 second cache still bounds the cost).
- Integer settings (`SMTP_PORT`, `CLAMAV_PORT`, and the other numeric settings) accept only an optional minus sign and ASCII digits: the underscore (`1_0`) and plus (`+5`) forms Python allows are now rejected at startup instead of being read as 10 and 5.
- The master migration URL, which carries the master database password, no longer stays in the app's config after the schema upgrade, including when the upgrade fails.
- Build inputs: the dev lock carries `python-dotenv` (never the image), so `flask` and `flask db` read `.env` in a local run; the builder installs a hash-locked `requirements-build.txt` (setuptools, wheel, packaging) first and the runtime lock with `--no-build-isolation`, so the source-only `flasgger` is built with hash-checked backends.
- Docs and CI only: the database-wide effect of `REVOKE CREATE ON SCHEMA public FROM PUBLIC` is stated in ADR 0008, the runbook and `docs/INTEGRATION.md` with the `GRANT CREATE` remedy; the README warns that `POSTGRES_PASSWORD` must be letters and digits (it is interpolated into `DATABASE_URL`) and a test keeps `.env.example` safe; the MinIO pin comments no longer overstate what Chainguard publishes, and a weekly `pinned-images` workflow checks that every digest-pinned CI image still resolves.
- `PUT /tasks/{id}` and `PUT /projects/{id}` no longer take the row lock before the team check: a caller outside the team is answered 404 without holding the row, so a team member's own PUT on the same row does not wait behind it. The lock is still taken before the `If-Match` check, which re-reads the row, so the lost-update protection is unchanged.
- Repository and CI hygiene: the worker entrypoint finds the application from its own location (and the image's `/app`), never from the working directory, so a `src` package planted where the process starts cannot shadow the real one; gunicorn clears only the metric files (`counter_*.db`, `histogram_*.db`, `summary_*.db`, `gauge_*_*.db`) from `PROMETHEUS_MULTIPROC_DIR` and leaves anything else, with a warning to use a dedicated directory; the test configuration writes attachments to a private `mkdtemp` directory instead of a fixed path under the shared temp directory; `var/`, `*.pem`, `*.key` and `secrets/` are in `.gitignore` and `.dockerignore`; `async-timeout` is pinned exactly (`5.0.1`); the Dockerfiles' base images and the CI service images are pinned by digest (CI's MinIO is now Chainguard's image, as in the dev stack, because the quay.io image no longer answers an unauthenticated pull); the CI jobs generate their `SECRET_KEY`, `JWT_SECRET_KEY` and MinIO credentials per run (masked) instead of committing them; the Schemathesis job uses a random per-run password (masked), listens on `127.0.0.1` and removes its user at the end; the CI summary and the commit-message check no longer put job data or a commit subject into a script or a workflow command.

- A comment's `author` is now `{id, username, full_name}` (it was the whole user payload: role, `is_active`, `team_id`, `email_verified` and the five notification preferences, which every reader of the task could see). A cursor whose timestamp has no UTC offset is `400` (it was read as UTC). `POST /tasks/{id}/watch` no longer answers `watching: true` when the insert failed for another reason than a concurrent duplicate: it re-reads the watch, then answers `200` if it exists, `404` if the task is gone and `409` otherwise.

- `METRICS_BIND` sets the address the internal `METRICS_PORT` listens on (an IP address; default `0.0.0.0`, as before, because a scraper reaches it over the pod or task network; an invalid value stops startup). The metrics carry queue and dead-letter counts and need no credentials, so the port must stay on that network.

- `SMOKE_PASSWORD` can be given as `SMOKE_PASSWORD_FILE` like every other secret (it was the one secret variable that only worked as plain environment).

- Documentation and test corrections from the review: INTEGRATION says a well-formed altered `cursor` is accepted (it is not signed) and that every list endpoint, `/tasks` included, uses the shared cursor helper; the sizing note says `send_daily_digest` is gone; the changelog no longer calls login "constant-time"; source comments that point at `docs/design-decisions.md` name Ephemeral-Deploy, where that file lives. New tests: `%` and `_` in a search term, an unknown project status on update, an unset `ENV` is production for the seed, the export lists watched tasks, the activity feed and a comment author expose no address, user agent or email, two concurrent `PUT`s with one ETag (PostgreSQL), and `REQUIRE_POSTGRES_TESTS=1` (set in CI) makes a missing PostgreSQL database an error instead of silently skipping the tests that need it. The notification dedup key has one definition (`dedup_cache_key`).

- The development compose stack reads its secrets, including the demo users' `SEED_*_PASSWORD` (its `init` service had stopped on `Refusing to seed default seed passwords into a non-local database`), from a git-ignored `.env` (start from `.env.example`; compose stops with a message for a missing one) and publishes every port on `127.0.0.1` only. The load-test override needs `LOADTEST=1` to start, and the load profile needs `LOAD_PASSWORD` (there is no built-in default).

- A wrong `current_password` on `PUT /users/{id}` now writes a `password_change_failed` audit row and counts against a limit of ten wrong guesses an hour per user: after that, password changes for that user answer `429` until the hour is over (a correct password and other profile edits are neither counted nor limited).

- `GET /tasks` pages with the shared keyset helper (`cursor_paginate`) like every other list endpoint instead of its own copy of the logic; nothing changes for a client.

- The webhook treats `408` and `429` answers as transient and retries them with backoff like a `5xx` (they were permanent failures); the text log format escapes the exception text inside a traceback as well as the message, so an exception built from user input cannot end the line and forge another; and `If-Match` is parsed as a list of quoted entity-tags instead of being split on every comma.

- Small fixes: the readiness probe logs "database is ahead of this build" once per revision per process instead of on every probe; an admin's user update that names a team that does not exist is refused before the admin rows are locked; the worker log restyling ignores a signal without a logger; `migrations/env.py` checks for logging handlers without reading `app.logger`; the load-test login records its own last rate-limited response as the failure; and tests clean up after themselves when an assertion fails.

- Upload content checks are tighter: `image/webp` needs `WEBP` at bytes 8 to 12 (a WAV or AVI, which also start with `RIFF`, is refused), and `text/plain` and `text/csv` accept an invalid UTF-8 byte nowhere, only a character cut off at the end of the 8 KiB sample (a lone `0xFF` used to pass).

- Personal data and secrets are kept out of two records: a profile update's audit row says `full_name` changed instead of storing the old and new name (and erasing a user strips the name from earlier rows), and a dead letter and the `failed permanently` log line carry only the exception class, not the first 200 characters of its message (which could hold a connection string).

- An API key with no expiry (made by an instance from before keys expired, during a rolling deploy) now expires `API_KEY_DEFAULT_DAYS` after it was created instead of never; only usable keys count towards the per-user cap (a key a password change already ended no longer blocks a new one); and `expires_in_days` is in the OpenAPI schema of `POST /api-keys`.

- Production now refuses an account-link template (`PASSWORD_RESET_URL`, `EMAIL_VERIFICATION_URL`, `REGISTRATION_URL`) that has `{token}` anywhere before the `#` (a template with the token in the query string and any fragment used to pass), and one that is not `https` (plain `http` only to localhost, a loopback or a private address).

- The smoke-test probe account is only ever the probe: `init_db` stops, changing nothing, if `SMOKE_USER` names an existing account that is not the probe (it used to reset the password of, and reactivate, any such account, `admin` included). The account is looked up and created under the initialiser lock, `SMOKE_USER` is required by `init_db` and the smoke test alike (the smoke test no longer guesses `smoke-probe`), and a database URL with no host part but `?host=<remote>` is no longer treated as local for the default-seed rule.

- A `405 Method not allowed` now carries the `Allow` header naming the methods the route accepts (it was dropped when the JSON error body replaced Flask's page).

- A wide set of defects found during the initial full-repo review: trusted-proxy handling, health-check semantics, migrations moved out of worker start, placeholder-secret rejection, request-ID propagation, a last-admin lockout guard, login timing equalised between known and unknown users (a password hash is computed either way; the response time is not guaranteed constant), refresh-token rotation, and more.

- A `User-Agent` longer than 255 characters no longer fails a login or registration with a 500 on PostgreSQL (and loses the audit row of a failed attempt): the audit log keeps the first 255 characters.

## [0.1.0] - 2026-09-20

Initial tagged baseline: the Flask project-management API extracted from Ephemeral-Deploy's `app/`, with CI (tests on Postgres, image builds) and pre-commit hooks green.

## Versioning

This project follows Semantic Versioning against the HTTP API contract documented in `docs/INTEGRATION.md`. Before `1.0.0` a breaking change is a minor version bump, listed at the top of that release. From `1.0.0` on, a breaking change to an existing endpoint, response shape, or the container contract is a major version bump; an additive, backward-compatible change (a new endpoint, a new optional field) is a minor bump; a fix with no contract change is a patch.
