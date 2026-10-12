# ── Stage 1: builder ─────────────────────────────────────────────────────────
# Compilers live here and nowhere else — gcc/build headers never reach the
# shipped image. --target=/opt/deps, not a venv: a venv breaks across base
# images. See Ephemeral-Deploy's docs/design-decisions.md#distroless-runtime-images.
FROM python:3.13-slim@sha256:70729b46c69b4f1e97c4822c1af3df53a1476cf5ddc6c087c0c10bc3a5678c2f AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# requirements.txt is the hash-locked lock generated from requirements.in (see CONTRIBUTING.md):
# --require-hashes refuses any package or file that is not in it.
# requirements-build.txt is the hash-locked pip, setuptools and wheel (pip is pinned there, not upgraded
# unpinned) that sdist-only packages (flasgger) need to build; they go into the builder's own site-packages, not /opt/deps,
# and --no-build-isolation makes pip use them instead of fetching an unchecked build env.
COPY requirements-build.txt requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements-build.txt \
    && pip install --no-cache-dir --require-hashes --no-build-isolation --target=/opt/deps -r requirements.txt


# ── Stage 2: runtime ─────────────────────────────────────────────────────────
# Distroless, not python:3.13-slim: no shell, no package manager, no curl.
# See Ephemeral-Deploy's docs/design-decisions.md#distroless-runtime-images.
FROM gcr.io/distroless/python3-debian13:nonroot@sha256:83aa8d4f74a4d7f7cf2d472054139bef71a927b76c680c0f2e1021d6b1d6d732

COPY --from=builder /opt/deps /opt/deps
ENV PYTHONPATH=/opt/deps \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# .dockerignore keeps tests, caches and local env files out of the image.
# nonroot base already runs as uid 65532 — no separate useradd/USER step.
COPY --chown=65532:65532 . /app/

# Stamped at build time (--build-arg VERSION=<tag or git describe>) so /health and
# / report the build. A runtime VERSION environment variable still overrides it.
# After the source COPY so a new stamp does not invalidate the dependency layers.
ARG VERSION=unknown
ENV VERSION=${VERSION}
LABEL org.opencontainers.image.version=${VERSION}

# Exec-form only: no shell to run `curl ... || exit 1` in.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python3", "/app/healthcheck.py"]

EXPOSE 5000

# ── Entry point explanation ───────────────────────────────────────────────────
# No ENTRYPOINT override — the distroless base's own python3 is kept, and
# CMD below is its arguments. See Ephemeral-Deploy's docs/design-decisions.md#distroless-runtime-images.
#
# --chdir src        → Gunicorn changes into /app/src before starting.
#                      This makes 'wsgi' resolve to /app/src/wsgi.py correctly,
#                      which works the same locally and under any orchestrator
#                      (no source volume mount needed).
#
# -c gunicorn.conf.py → bind, worker class, workers (2), threads (2), timeout
#                      (120 s) and graceful_timeout (30 s). The image has no
#                      shell to expand variables in this CMD, so the file reads
#                      WEB_CONCURRENCY, GUNICORN_THREADS, GUNICORN_TIMEOUT and
#                      GUNICORN_GRACEFUL_TIMEOUT. Defaults match the values
#                      that used to be flags here. 2 workers is the safe value
#                      for a 0.25 vCPU / 512 MB task; gthread is what makes
#                      --threads take effect (the default 'sync' ignores it).
# ─────────────────────────────────────────────────────────────────────────────
CMD ["-m", "gunicorn", \
    "--chdir", "src", \
    "-c", "/app/gunicorn.conf.py", \
    "wsgi:app"]
