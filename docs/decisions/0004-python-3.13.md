# 0004: Python 3.13 on distroless debian13

## Context

The image build needs a distroless base for a minimal, non-root, shell-less runtime. `gcr.io/distroless/python3-debian12:nonroot` ships Python 3.11.2 and `gcr.io/distroless/python3-debian13:nonroot` ships Python 3.13.5; there is no distroless image for 3.12, which was the original target.

## Decision

Move to Python 3.13, on `python3-debian13`. Both Dockerfiles' builder stage moved to `python:3.13-slim` to match.

## Consequences

- `psycopg2-binary` had to move from 2.9.9 to 2.9.10, the first release with a cp313 wheel. The builder stage is `python:3.13-slim` with `gcc` and `libpq-dev`, so the older pin would compile from source there; the pin is about the wheel, not missing build headers. No other pinned dependency needed a change.
- CI (`ci.yml`, `pre-commit.yml`) and the documented minimum Python version (README, INTEGRATION.md) moved to 3.13 alongside the images, so the tested version and the shipped version stay identical.
- Verified: both images build, the interpreter reports 3.13.5, `src.app` and `src.celery_worker` import cleanly, and the full suite passes on 3.13 with the same counts as on the previous version.
