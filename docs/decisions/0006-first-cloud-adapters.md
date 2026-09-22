# 0006: First cloud adapters and their order

## Context

Portability requires every external service (storage, email, search, secrets, tracing) to sit behind an interface with a provider chosen by env var, per the repo's design requirement. Building all of them at once has no payoff before any of them are proven against a real feature.

## Decision

Build all four planned backends (storage, email, search extension points aside — storage and email first), in this order: S3-compatible object storage and SMTP email first, because F1 (attachments) and F2 (notifications) need them immediately; Azure and GCS storage adapters after the shared contract-test suite exists, so a new provider only has to pass the same suite the first one did.

## Consequences

- X2 builds `StorageBackend` and `EmailBackend` with a `local` default (zero extra infrastructure) and a contract-test suite run against every implementation (MinIO and MailHog in CI).
- Azure and GCS adapters are backlog items until a consumer actually needs them; they are not blocking Stage 6.
- `STORAGE_BACKEND`/`EMAIL_BACKEND` env selectors, and the adapter interfaces themselves, are a contract surface documented in `INTEGRATION.md` once X2 lands.
