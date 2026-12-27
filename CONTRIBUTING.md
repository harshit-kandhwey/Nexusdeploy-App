# Contributing

## Setup

```bash
pip install --require-hashes -r requirements-build.txt   # hashed build backends first: --no-build-isolation needs them installed
pip install --require-hashes --no-build-isolation -r requirements-dev.txt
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
pytest tests/ -n auto --maxprocesses=8 --cov=src --cov-report=term-missing --cov-fail-under=85   # needs Redis on :6379
flake8 . --max-line-length=120 --exclude=migrations/ && black --check . && isort --check . && bandit -r src/ -ll
```

- Tests run on in-memory SQLite by default. To run them on Postgres (as CI does), set `TEST_DATABASE_URL=postgresql://user:pass@localhost:5432/nexusdeploy_test`. The database must be on a local host (`localhost`, a loopback address, `host.docker.internal` or a bare service name) and its name must start or end with `test`: the suite drops every table it creates and refuses to run against anything else. `DATABASE_URL` is never used for tests.
- A model change needs `flask db migrate -m "..."`; commit the generated revision.
- A new guard/test isn't trusted until you have watched it fail on the bug it catches (plant the bug, see red, remove it, see green).
- Changes to the contract with the infrastructure repo (image entrypoints, env vars, health endpoints, the one-shot `src.*` tasks: the contract is `docs/INTEGRATION.md`) must land in both repos together.

## Dependencies

- `requirements.in` lists the direct runtime dependencies, each pinned exactly. `requirements.txt` is the hash-locked lock generated from it: every package, transitive ones included, with the SHA-256 of every wheel and sdist on PyPI for that version. The images and CI install the lock with `pip install --require-hashes`, so a package or file that is not in it is refused. Never edit `requirements.txt` by hand.
- `requirements-dev.in` adds the test tools (`pytest`, `pytest-cov`, `pytest-xdist`, `schemathesis`) on top of `requirements.in`; `requirements-dev.txt` is its lock, at the same versions as the runtime lock. It is for tests and CI only, so `pytest` never ships in an image. Add a runtime library to `requirements.in` and a test-only tool to `requirements-dev.in`.
- To update or add a package, change its pin in the `.in` file and regenerate both locks on Python 3.13 (the version of the images), for example in a throwaway container: `pip install pip-tools`, then `pip-compile --generate-hashes --allow-unsafe --strip-extras --output-file=requirements.txt requirements.in` followed by `pip-compile --generate-hashes --allow-unsafe --strip-extras --output-file=requirements-dev.txt requirements-dev.in` (always in this order, the dev lock is constrained by the runtime one). Run the suite and build both images. Keep `boto3` and `botocore` on the same version. Dependabot's pip updater understands the `.in` and `.txt` pair; if it is enabled, check that its pull request changes both and that the hashes were regenerated.
- `requirements-build.txt` is a small hash-locked file holding `pip` itself and the build backends (`setuptools`, `wheel` and `wheel`'s dependency `packaging`) that sdist-only packages in the lock, such as `flasgger`, need; the images install it first (so pip is the pinned, hashed one, never `--upgrade pip`) and then install `requirements.txt` with `--no-build-isolation`, so nothing is built from an unchecked build environment. To regenerate it, find the current versions with `pip download pip setuptools wheel` on Python 3.13 in a throwaway container and write each pin with its `pip hash` value; add a package there only if a `--no-build-isolation` image build fails for lack of it.
- CI's `pip-audit` fails the build on a known vulnerability in `requirements.txt`; an accepted finding needs `--ignore-vuln ID` with the reason in a comment. The lint tools CI installs (`flake8`, `black`, `isort`, `bandit`, `pip-audit`) are pinned exactly, and the first four must match the revisions in `.pre-commit-config.yaml`.
- `python-dotenv` is a dev-only dependency (`requirements-dev.in`, never `requirements.in` or an image): it is what lets the `flask` and `flask db` commands read `.env` in a local run outside Docker, and the application itself never imports it. `python-dateutil` is not a direct dependency because nothing imports it; it stays in the lock only because `botocore` requires it.
