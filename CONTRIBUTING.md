# Contributing

## Setup

```bash
pip install -r requirements-dev.txt
cp .env.example .env          # git-ignored; the compose file reads its secrets from it
docker compose up -d          # postgres + redis + api + worker + beat + redis-commander
```

API: http://localhost:5000, Swagger UI: http://localhost:5000/apidocs. The stack's ports are bound to `127.0.0.1` only. The same `.env` serves running outside Docker.

## Pre-commit hooks

```bash
pip install pre-commit
pre-commit install --install-hooks   # commit, commit-msg and pre-push hooks
pre-commit run --all-files         # run everything by hand
```

On every commit: whitespace, YAML/TOML/JSON, private-key and secret scans (gitleaks), black, isort, flake8, bandit and Prettier. Commit messages must follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`, `revert`). On push: the test suite on SQLite (needs Redis on `localhost:6379`). CI runs the same hooks (`.github/workflows/pre-commit.yml`) plus a full-history secret scan. `migrations/` is excluded from every hook.

## Before opening a PR

```bash
pytest tests/ -v --cov=src --cov-report=term-missing --cov-fail-under=85   # needs Redis on :6379 (DB 15)
flake8 . --max-line-length=120 --exclude=migrations/ && black --check . && isort --check . && bandit -r src/ -ll
```

- Tests run on in-memory SQLite by default. To run them on Postgres (as CI does), set `TEST_DATABASE_URL=postgresql://user:pass@localhost:5432/nexusdeploy_test`. The name must contain a `test` token: the suite drops every table it creates and refuses to run against anything else. `DATABASE_URL` is never used for tests.
- A model change needs `flask db migrate -m "..."`; commit the generated revision.
- A new guard/test isn't trusted until you have watched it fail on the bug it catches (plant the bug, see red, remove it, see green).
- Changes to the contract with the infrastructure repo (image entrypoints, env vars, health endpoints, the one-shot `src.*` tasks: the contract is `docs/INTEGRATION.md`) must land in both repos together.

## Dependencies

- `requirements.txt` is what the images install; `requirements-dev.txt` adds the test tools on top of it (`-r requirements.txt`), so `pytest` never ships in an image. Add a runtime library to the first and a test-only tool to the second.
- Every version is pinned exactly. To update one, change its pin, run the suite, and build both images. Keep `boto3` and `botocore` on the same version. CI's `pip-audit` fails the build on a known vulnerability in `requirements.txt`; an accepted finding needs `--ignore-vuln ID` with the reason in a comment.
- Hash pinning (`--require-hashes`) is not used.
