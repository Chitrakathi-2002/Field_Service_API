# One image, several roles (selected by the compose `command`):
#   api      uvicorn app.main:app            (default CMD)
#   worker   python -m app.worker
#   migrate  alembic upgrade head
#
# Targets:
#   runtime   production image: app code + pinned runtime deps, non-root, no tests, no secrets
#   dev       runtime + test tools + tests (docker compose --env-file ../.env exec api pytest)
#   infratest dev + docker CLI, for the infrastructure test runner only
#
# Build context: the Field_Service_API directory (see docker-compose.yml).

ARG PYTHON_IMAGE=python:3.14.11-slim-trixie
ARG DOCKER_CLI_IMAGE=docker:29.6.1-cli

# ---------------------------------------------------------------------------- base
FROM ${PYTHON_IMAGE} AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --home-dir /app --no-create-home \
      --shell /usr/sbin/nologin app
WORKDIR /app

# ---------------------------------------------------------------------------- deps
FROM base AS deps
COPY requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/venv \
 && pip install --no-compile -r /tmp/requirements.txt

FROM deps AS deps-dev
COPY requirements-dev.txt /tmp/requirements-dev.txt
RUN pip install --no-compile -r /tmp/requirements-dev.txt

# ---------------------------------------------------------------------------- runtime
FROM base AS runtime
ARG APP_VERSION=0.3.0
ARG GIT_SHA=unknown
LABEL org.opencontainers.image.title="field-service-api" \
      org.opencontainers.image.version="${APP_VERSION}" \
      org.opencontainers.image.revision="${GIT_SHA}"
ENV APP_VERSION=${APP_VERSION}
COPY --from=deps /opt/venv /opt/venv
COPY --chown=root:root alembic.ini pyproject.toml ./
COPY --chown=root:root alembic ./alembic
COPY --chown=root:root app ./app
COPY --chown=root:root scripts ./scripts
# Code is owned by root and read-only for the app user; nothing in /app needs to be writable.
USER app
EXPOSE 8000 9100
STOPSIGNAL SIGTERM
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--no-access-log", "--timeout-graceful-shutdown", "20"]

# ---------------------------------------------------------------------------- dev
FROM runtime AS dev
USER root
COPY --from=deps-dev /opt/venv /opt/venv
COPY --chown=root:root tests ./tests
# pytest's cache would need a writable /app; disable it instead.
ENV PYTEST_ADDOPTS="-p no:cacheprovider"
USER app

# ---------------------------------------------------------------------------- infratest
FROM ${DOCKER_CLI_IMAGE} AS docker-cli
FROM dev AS infratest
USER root
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
# Runs as root only because it talks to the Docker socket (dev/test profile only, never prod).
