# 0005: `/metrics` is internal-only

## Context

Prometheus multiprocess mode makes `/metrics` correct under gunicorn (S10), but the endpoint itself was still exposed on the public port, alongside the application's own routes.

## Decision

`/metrics` is served on an internal port when `METRICS_PORT` is set. Until a deployment sets it, the existing `/metrics` path on the public listener still exists, so the consuming orchestrator must keep that listener off the public network.

## Consequences

- `METRICS_PORT` is additive: when unset, the existing public `/metrics` path is unchanged for scrapers already using it, so this is not yet a breaking contract change.
- Locking it down for good (removing the public path once every scraper has moved) is an infra-repo decision — Ephemeral-Deploy's and Kubeforge's monitoring setup, not this repo's.
- This repo's obligation is documenting the internal port and its port number in `INTEGRATION.md`, which is done.

## Amendment (2026-10-04): production fails closed

The decision above left the public `/metrics` path on whenever `METRICS_PORT` was unset, which made the unsafe state the default: a deployment that forgot the variable published queue names, endpoint names and status counts to anyone who could reach the port. Production startup now refuses an unset `METRICS_PORT`, so `/metrics` is never on the public listener in production. Outside production the public path is unchanged. The deployment must set `METRICS_PORT` and scrape the internal port.
