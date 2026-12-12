# TaskPilot cloud API — production Linux image (Phase 4).
#
# Build context: backend/ (see .dockerignore: an allow-list; .env, keys, databases and
# backups are never sent to Docker).
#
#   docker build -t taskpilot-api .                       # production image (last stage)
#   docker build --target test -t taskpilot-api-test .    # adds test deps + PostgreSQL
#
# The production stage is deliberately LAST: a builder that selects no target (Render has
# no build-target setting) gets the production image, never the test image.
#
# All configuration (secrets included) comes from the platform's environment at runtime;
# nothing secret is baked into the image. TASKPILOT_ENV defaults to production, so the
# container refuses to start until a complete production configuration is supplied.

FROM python:3.14-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    LANG=C.UTF-8

# LibreOffice (headless, no GUI stack) and fonts for faithful document conversion;
# tini reaps LibreOffice child processes and forwards signals.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libreoffice-writer-nogui libreoffice-calc-nogui libreoffice-impress-nogui \
      fonts-dejavu-core fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea fonts-noto-core \
      tini \
 && rm -rf /var/lib/apt/lists/*

# Unprivileged runtime user; it owns only the job storage folder.
RUN groupadd --system --gid 10001 taskpilot \
 && useradd --system --uid 10001 --gid taskpilot --home-dir /home/taskpilot --create-home \
      --shell /usr/sbin/nologin taskpilot \
 && install -d -o taskpilot -g taskpilot -m 0700 /var/lib/taskpilot /var/lib/taskpilot/jobs

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Application code stays root-owned and read-only for the runtime user.
COPY main.py optimizer_service.py security_headers.py db_migrations.py ./
COPY auth ./auth
COPY cloud ./cloud
COPY conversion ./conversion
COPY organizer ./organizer
COPY local_data ./local_data
COPY docker ./docker

ENV TASKPILOT_ENV=production \
    TASKPILOT_RUNTIME_MODE=cloud \
    TASKPILOT_CLOUD_STORAGE_DIR=/var/lib/taskpilot/jobs \
    HOME=/home/taskpilot \
    PORT=10000

USER taskpilot
EXPOSE 10000

HEALTHCHECK --interval=30s --timeout=6s --start-period=40s --retries=3 \
  CMD ["python", "/app/docker/healthcheck.py"]

ENTRYPOINT ["/usr/bin/tini", "--"]
# One worker: cloud jobs run in-process threads and their files live on this container's disk.
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port \"${PORT:-10000}\" --workers 1 --no-server-header --timeout-graceful-shutdown 30"]


# ── Test image: same runtime plus test dependencies and a PostgreSQL server for
#    throw-away clusters. Never deployed.
FROM base AS test
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql \
 && rm -rf /var/lib/apt/lists/* \
 && ln -s "$(ls -d /usr/lib/postgresql/*/bin | sort -V | tail -1)" /opt/pgbin
COPY requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY test_*.py ./
# Older suites use the module-level app, which is the desktop app by default; the cloud
# suites build their cloud app explicitly.
ENV TASKPILOT_ENV=test \
    TASKPILOT_RUNTIME_MODE=desktop \
    TASKPILOT_EMAIL_MODE=mock \
    TASKPILOT_PG_BIN=/opt/pgbin \
    TASKPILOT_CLOUD_STORAGE_DIR=/tmp/taskpilot_cloud_jobs
USER taskpilot
CMD ["python", "-m", "unittest", "-v"]


# ── Production image: identical to `base` (non-root user, read-only code, health check,
#    single uvicorn worker). Kept as the final stage so it is the default build.
FROM base AS runtime
