# Field Service API: Docker infrastructure

How the backend runs in containers: what each service is for, the commands you need, how to see health, logs and metrics, how to test the stack, and how this maps to production.

All containers belong to the Docker Compose project **`salesapp`**, set by `name: salesapp` in `docker-compose.yml`. They stay separate from other stacks on the same machine, such as `peedhee`.

---

## 1. Quick start

Prerequisites: Docker Desktop, or Docker Engine with Compose v2.24 or later.

```bash
cp .env.example ../.env          # Windows: Copy-Item .env.example ..\.env
# Edit the workspace-root .env: POSTGRES_PASSWORD, JWT_SECRET_KEY, GRAFANA_ADMIN_PASSWORD (and DATABASE_URL for host tools)

docker compose --env-file ../.env up -d --build  # db -> migrate -> api + worker, plus mailpit (dev)
docker compose --env-file ../.env ps             # every service should be "healthy"; migrate "Exited (0)"
```

These scripts do the same and wait until everything is healthy:
- `powershell -File infrastructure\scripts\dev_up.ps1 [-Monitoring]`
- `sh infrastructure/scripts/dev_up.sh [monitoring]`

| What | URL (localhost only) |
|---|---|
| API docs (Swagger) | http://localhost:8000/docs |
| Readiness | http://localhost:8000/api/v1/health/ready |
| Mailpit: every email the stack sends | http://localhost:8025 |
| Grafana (`--profile monitoring`) | http://localhost:3000 (admin and `GRAFANA_ADMIN_PASSWORD` from `.env`) |
| Prometheus (`--profile monitoring`) | http://localhost:9090 |
| Adminer (`--profile tools`) | http://localhost:8081 (server `db`) |

Development accounts come from `docker compose --env-file ../.env exec api python -m scripts.seed_dev`, which refuses to run in production:
- `admin@fieldservice.com` / `Admin@123`
- `supervisor@fieldservice.com` / `Supervisor@123`
- `exec@fieldservice.com` / `Exec@123`

---

## 2. Architecture

**A modular monolith with one background worker.** The API is a single FastAPI application with layered modules. A second process from the **same image** runs background jobs and schedules. Splitting into microservices would add network hops and distributed failure modes without benefit at 50–200 users.

```text
                       127.0.0.1:8000
  Flutter app ───────────────▶ api  (FastAPI, 1 uvicorn process)──┐        metrics :9100 (internal)
                                │   writes jobs in the same        │
                                │   transaction as the change      ▼
                                └──────────────▶ db (PostgreSQL 16) ◀── worker (jobs + scheduler)
                                                   ▲                       │ metrics :9101 (internal)
  migrate (one-shot: alembic upgrade head) ────────┘                       └──▶ SMTP (Mailpit in dev)

  monitoring profile:  Prometheus ◀── scrapes api, worker, postgres-exporter, cAdvisor, Loki, Alloy, Grafana
                       Alloy ── reads container logs (Docker API) ──▶ Loki ◀── Grafana ──▶ Prometheus
```

### Why no Redis or Celery

Background work is low-volume: emails, reminders, nightly summaries. PostgreSQL is already required, so jobs live in the `background_jobs` table:

- Workers claim jobs with `SELECT … FOR UPDATE SKIP LOCKED`, so several workers are safe.
- A job is committed in the **same transaction** as the business change that needs it. It cannot be lost, and it cannot fire for a change that rolled back.
- Retries use exponential backoff: about 10 s, 20 s, 40 s and so on, capped at 1 h. After `max_attempts` a job becomes `dead`.
- A `dedupe_key` stops duplicate open jobs, for example a double-clicked "forgot password".
- Jobs left `running` by a crashed worker are requeued after `JOB_LOCK_TIMEOUT_MINUTES`.
- Payloads never contain secrets. The reset-email job carries a user id, and the worker generates the token itself.

**When Redis would be justified:** running more than one API container, because the login rate limiter is in-process memory, or a caching or real-time requirement.

### Scheduler

The scheduler runs inside the worker, and schedules are declared in code (`app/jobs/scheduler.py`). Each due slot inserts a `scheduled_job_runs` row that is unique per schedule name and slot time, so a slot fires once even if several workers tick together. Firing a slot just enqueues a normal job.

| Schedule | When | Job |
|---|---|---|
| `scheduler-heartbeat` | every minute | `system.scheduler_heartbeat`: proves the scheduler and worker run end to end |
| `daily-cleanup` | 03:15 `BUSINESS_TIMEZONE` | `system.cleanup`: deletes finished jobs after 14 days, dead jobs after 56 days, expired sessions and reset links |

Future work (follow-up reminders, daily and weekly summaries, AI insights) is added as new handlers in `app/jobs/handlers.py` plus entries in `SCHEDULES`.

### Services

| Service | Container | Image (pinned) | Starts with | Purpose |
|---|---|---|---|---|
| `db` | field-service-db | postgres:16.16-alpine3.24 | default | Database. Volume `salesapp_postgres_data`. |
| `migrate` | field-service-migrate | app image | default | Waits for the DB, runs `alembic upgrade head`, exits 0. It never downgrades. |
| `api` | field-service-api | app image | default | HTTP API. |
| `worker` | field-service-worker | app image | default | Jobs and scheduler. |
| `mailpit` | field-service-mailpit | axllent/mailpit:v1.35.1 | default (dev only) | Catches all outgoing email. |
| `prometheus` | field-service-prometheus | prom/prometheus:v3.17.0 | `--profile monitoring` | Metrics and alert rules. |
| `grafana` | field-service-grafana | grafana/grafana:13.3.3 | `--profile monitoring` | Dashboard (provisioned). |
| `loki` | field-service-loki | grafana/loki:3.7.11 | `--profile monitoring` | Log store, 7-day retention. |
| `alloy` | field-service-alloy | grafana/alloy:v1.23.0 | `--profile monitoring` | Ships container logs to Loki. It replaces Promtail, which reached end of life in March 2026. |
| `postgres-exporter` | field-service-postgres-exporter | prometheuscommunity/postgres-exporter:v0.21.1 | `--profile monitoring` | Database metrics. |
| `cadvisor` | field-service-cadvisor | gcr.io/cadvisor/cadvisor:v0.55.1 | `--profile monitoring` | Container CPU and memory. Verified on Docker Desktop (WSL2). |
| `adminer` | field-service-adminer | adminer:6.3.2 | `--profile tools` (dev) | Database browser. |
| `infra-tests` | field-service-infra-tests | app image (infratest target) | `--profile test` (dev) | Infrastructure test runner. |

**Networks:**
- `salesapp_backend` is **internal**, with no route outside. Only db, api, worker, migrate, the exporter, Prometheus and Mailpit are on it.
- `salesapp_edge` carries published ports and outbound SMTP.
- `salesapp_observability` is for the monitoring stack.

**Volumes:** `salesapp_postgres_data`, `salesapp_prometheus_data`, `salesapp_grafana_data`, `salesapp_loki_data`, `salesapp_alloy_data`. They survive `docker compose --env-file ../.env down`; only `down -v` deletes them, and no script here does that.

### Files

```text
Field_Service_API/
├── docker-compose.yml              base stack (production-shaped) + monitoring profile
├── docker-compose.override.yml     development additions (auto-loaded)
├── docker-compose.prod.yml         production overlay (use with -f)
├── .dockerignore  .env.example  requirements.txt  requirements-dev.txt
├── app/jobs/                       queue, registry, handlers, scheduler
├── app/worker.py                   worker process (python -m app.worker)
├── app/core/logging.py             JSON logs, request ids, redaction, access log
├── app/core/metrics.py             Prometheus metrics
├── scripts/wait_for_db.py          start-up retry used by migrate
├── tests/infrastructure/           tests against the running stack
└── infrastructure/
    ├── docker/Dockerfile           one image: targets runtime, dev, infratest
    ├── monitoring/prometheus/      prometheus.yml, alerts.yml
    ├── monitoring/grafana/         provisioning/ + dashboards/field-service-overview.json
    ├── monitoring/loki/loki.yml
    ├── monitoring/alloy/config.alloy
    └── scripts/                    dev_up, backup_db, restore_db, test_backend, test_infra (.ps1 + .sh),
                                    build_dashboard.py
```

---

## 3. Everyday commands

```bash
docker compose --env-file ../.env up -d --build                 # start / apply code or config changes
docker compose --env-file ../.env ps                            # status and health of every container
docker compose --env-file ../.env logs -f                       # all logs
docker compose --env-file ../.env logs -f api                   # one service: api | worker | db | migrate | mailpit
docker compose --env-file ../.env logs --tail=200 -f worker     # last 200 lines, then follow
docker compose --env-file ../.env restart api                   # restart one service (or all: docker compose --env-file ../.env restart)
docker compose --env-file ../.env down                          # stop and remove containers; ALL DATA IS KEPT

docker compose --env-file ../.env --profile monitoring up -d    # add the monitoring stack
docker compose --env-file ../.env --profile monitoring down     # stop everything including monitoring (data kept)
docker compose --env-file ../.env --profile tools up -d adminer # database browser

docker compose --env-file ../.env exec api alembic current      # migration state (migrate applies upgrades on start)
docker compose --env-file ../.env exec api alembic upgrade head # apply migrations manually (same as migrate service)
docker compose --env-file ../.env exec api python -m scripts.seed_dev   # development accounts
docker compose --env-file ../.env exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'   # SQL shell
```

In development the API reloads on code changes and the worker restarts on code changes. After changing `requirements*.txt`, the Dockerfile or migrations, rebuild with `docker compose --env-file ../.env up -d --build`.

---

## 4. Health, logs and metrics

### Health endpoints

| Endpoint | Meaning | Used by |
|---|---|---|
| `/api/v1/health`, `/api/v1/health/live` | The process is up. It never checks dependencies, so a DB outage does not cause restart loops. | Humans, liveness probes |
| `/api/v1/health/ready` | 200 when the database answers **and** the schema is at the migration head, otherwise 503. It also reports the worker heartbeat (`ok`, `stale` or `unknown`) without failing on it. | The Docker health check of `api`, load balancers |

Example response: `{"status":"ok","checks":{"database":"ok","migrations":"ok","worker":"ok"}}`. Responses never contain hosts, versions or error texts.

The worker's Docker health check uses a heartbeat file, which it touches every 15 s while its loop is healthy.

### Logs

Every application line is one JSON object:

```json
{"timestamp":"2026-12-22T02:25:23.509+00:00","level":"INFO","service":"worker","environment":"development",
 "logger":"app.worker","message":"Job succeeded","request_id":"req_…","job_id":"35c3…","job_type":"…","duration_ms":12}
```

- **Request ids:** every response carries `X-Request-ID`, and error bodies include it. Jobs created by a request keep it as their `correlation_id`, and worker log lines for that job carry the same `request_id`. Paste one into the dashboard's "Follow one request id" panel, or use:
  - Loki: `{project="salesapp"} | request_id="req_…"`
  - the jobs API: `GET /api/v1/system/jobs?correlation_id=req_…`
  - plain Docker: `docker compose --env-file ../.env logs api worker | findstr req_…` (`grep` on Linux)
- **Access log:** one line per request, with method, **route template** (for example `/customers/{customer_id}`, so record ids and query strings never appear), status and duration. Requests over `SLOW_REQUEST_MS` are logged as WARNING and 5xx responses as ERROR.
- **Security events:** WARNING lines with `event` set to `auth.login_failed`, `auth.locked`, `auth.token_reuse` or `security.denied`, the last with codes such as `IDOR_DENIED` and `RATE_LIMITED`.
- **Errors:** `db.unavailable`, `db.error`, `db.integrity_error` and `app.unhandled`, each with a stack trace.
- **Never logged:** passwords, tokens, secrets, credentials in URLs, request bodies, and email bodies (reset links). A redaction filter masks sensitive keys and patterns as a second line of defence. The infrastructure tests check that a login password and bearer tokens do not appear in the logs.
- **Retention:**
  - Docker rotates each container's log at 10 MB and keeps 5 files.
  - Loki keeps logs for 7 days (`loki.yml`).
  - Prometheus keeps metrics for 15 days (`PROMETHEUS_RETENTION`).

### Metrics and dashboard

The API and worker expose Prometheus metrics on internal ports 9100 and 9101. These ports are not published and the API port does not route them, so only Prometheus on the internal network can reach them. Grafana requires a login (anonymous access and sign-up are off), and Prometheus is bound to localhost.

The **Field Service: Overview** dashboard is provisioned and read-only. It shows:
- **Services:** an up/down tile per scrape target, worker heartbeat age, database up.
- **API:** request rate by status, p50/p95/p99 latency, 4xx/5xx share, the endpoints producing errors, the slowest endpoints.
- **Database:** app pool in use against pool size, PostgreSQL connections, reachability from api and worker.
- **Jobs:** outcomes (succeeded, retrying, dead), queue by status, failed jobs by type, duration, seconds since each schedule last fired.
- **Resources:** container CPU and memory (cAdvisor), process memory.
- **Logs:** errors and warnings from all services, and a request-id follower.

**Alert rules** (in `prometheus/alerts.yml`, visible in Prometheus and Grafana): ServiceDown, DatabaseDown, ApiHighErrorRate, ApiSlowRequests, BackgroundJobsDead, JobBacklog, WorkerHeartbeatStale, SchedulerNotFiring, ContainerMemoryHigh. **No notification channel is configured yet.** Add Alertmanager or a Grafana contact point once someone is on call.

To change the dashboard, edit `infrastructure/scripts/build_dashboard.py`, run it, then commit the regenerated JSON.

### Job status

These endpoints are admin-only:
- `GET /api/v1/system/jobs?status=dead|retrying|…&job_type=…&correlation_id=…`
- `GET /api/v1/system/jobs/{id}`
- `GET /api/v1/system/jobs/stats`

`POST /api/v1/system/jobs/test` enqueues a job that succeeds or fails on purpose (`{"fail": true}`). It exists **only when `APP_ENV` is not production**.

---

## 5. Tests

| Command | What it runs |
|---|---|
| `docker compose --env-file ../.env exec api pytest -v` | Unit and integration suite on in-memory SQLite: auth, RBAC, scope isolation, jobs, scheduler, health, redaction |
| `sh infrastructure/scripts/test_backend.sh postgres` (or `test_backend.ps1 -Postgres`) | The same suite on PostgreSQL, plus the migration round trip (upgrade, no-drift check, downgrade, upgrade). It uses the disposable databases `field_service_test` and `field_service_test_migrations` in the stack's db. The suite refuses any database whose name lacks "test". |
| `sh infrastructure/scripts/test_infra.sh [monitoring]` (or `test_infra.ps1 [-Monitoring]`) | Infrastructure tests against the running stack (below) |

The infrastructure tests are in `tests/infrastructure/test_stack.py`. They run in the `infra-tests` container, which can use the Docker API to restart the database.

| # | Check |
|---|---|
| 1–4 | db, api, worker and mailpit are running and healthy; migrate exited 0 |
| 5–7 | Readiness reports the database, migrations and worker all `ok`; `alembic current` is at head; request ids come back |
| 8–10 | Unauthenticated requests get 401; an executive is refused admin endpoints (403); an admin is allowed; a wrong password gets 401 |
| 11 | forgot-password → job → worker → **exactly one** email in Mailpit, even when the request is sent twice |
| 12 | The scheduler heartbeat job runs and succeeds |
| 13 | A failing job is retried, then dead-lettered. The worker logs a WARNING (retrying) and an ERROR (dead) carrying the originating request id and the error type. |
| — | Logs are JSON, and neither the login password nor bearer tokens appear in them |
| 14 | Data survives `docker restart field-service-db` |
| 15 | With the db **stopped**: ready returns 503 and live stays 200. Once it is back, ready returns 200 and the worker processes jobs again, **without the api or worker restarting**. |
| monitoring | Prometheus scrapes api, worker, postgres, loki, alloy and grafana; Grafana rejects anonymous access and has the dashboard; Loki returns the log lines for a request id |

The infrastructure tests restart and stop the **development** database. Do not point them at production.

---

## 6. Database: migrations, backup, restore

- **Migrations:** the `migrate` service runs `alembic upgrade head` on every `up`, and `api` and `worker` start only after it succeeds. It never downgrades, resets or seeds. Create a new migration with:

  ```bash
  docker compose --env-file ../.env exec api alembic revision -m "describe change"
  ```

  This needs the dev bind-mount; on Windows, write the file in `alembic/versions/` directly. Then run `docker compose --env-file ../.env up -d` to apply it.
- **Backup:** run `powershell -File infrastructure\scripts\backup_db.ps1` or `sh infrastructure/scripts/backup_db.sh`. This writes `backups/<db>_<UTC>.dump` (pg_dump custom format, verified readable) into a gitignored folder. Copy backups off the machine.
- **Restore:** run `restore_db.ps1 <file>` or `restore_db.sh <file>`. It is **destructive** and asks you to type the database name. It stops api and worker, restores in one transaction, then starts them again.
- **Never:** `docker compose --env-file ../.env down -v`, `docker volume rm salesapp_postgres_data`, or `alembic downgrade` against real data.

---

## 7. Configuration and secrets

- All settings come from the local workspace-root `.env`; `.env.example` documents every variable. Compose passes each service only the variables it needs. Images contain no secrets, and `.dockerignore` excludes `.env`.
- `POSTGRES_PASSWORD` takes effect only when the volume is first created. With an existing volume it must match that volume's password.
- **Rotating secrets:**
  - **JWT_SECRET_KEY:** change it in the workspace-root `.env`, then `docker compose --env-file ../.env up -d`. Every session ends and users sign in again.
  - **Database password:** run `ALTER USER postgres PASSWORD '…';` in psql, update `POSTGRES_PASSWORD` and `DATABASE_URL` in the workspace-root `.env`, then `docker compose --env-file ../.env up -d`.
  - **SMTP and Grafana:** update the workspace-root `.env`, then `docker compose --env-file ../.env up -d`. For Grafana, change the password in the UI too, because it is stored in `grafana_data` after the first start.
- **Containers:**
  - The api, worker and migrate containers run as a non-root user (uid 10001), with a read-only root filesystem, `no-new-privileges` and all Linux capabilities dropped. `/tmp` is a small tmpfs.
  - Memory limits are set per service.
- **Exposure:** every published port binds to `127.0.0.1`. The database, Prometheus, Loki and the metrics ports are never public.
- **Versions:** all images are pinned to exact versions; nothing uses `latest`. Python dependencies are pinned in `requirements.txt` and `requirements-dev.txt`.

### Updating dependencies

Edit `pyproject.toml`, install into the local venv and run the tests. Then regenerate the lock files inside the Linux image, so platform-specific packages such as `uvloop` resolve correctly:

```bash
pip freeze --exclude-editable > /tmp/constraints.txt   # from the tested venv
docker run --rm -v "$PWD:/src:ro" -v /tmp:/out python:3.14.11-slim-trixie sh -c \
  "cp -r /src /tmp/s && cd /tmp/s && python -m venv /v && /v/bin/pip install -q -c /out/constraints.txt . \
   && /v/bin/pip freeze --exclude-editable | grep -v field-service-api"
```

Paste the result into `requirements.txt`; the dev extras go in `requirements-dev.txt`.

---

## 8. Production

Run production with:

```bash
docker compose --env-file ../.env -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

The dev override is not loaded when `-f` is given. The production overlay:
- uses **managed PostgreSQL** in an India region, so the `db` container is disabled and `DATABASE_URL` is required (use `?ssl=require`);
- sets `APP_ENV=production`, which turns off API docs and diagnostic endpoints, and enforces a strong JWT secret and SMTP STARTTLS;
- excludes Mailpit, Adminer, the test runner, source mounts and reload;
- binds the API to `127.0.0.1` behind a reverse proxy;
- unpublishes Prometheus, and binds Grafana to localhost (reach it over an SSH tunnel or VPN);
- expects postgres-exporter to use a read-only role with `pg_monitor`.

Checked: `docker compose --env-file ../.env -f docker-compose.yml -f docker-compose.prod.yml config` validates. The `runtime` image builds and runs as uid 10001 with a read-only filesystem, and the worker exits cleanly with code 0 on SIGTERM. **Not yet built:** a full production deployment, the reverse proxy and a backup schedule. Those belong to the hosting milestone.

| Topic | Recommendation |
|---|---|
| Orchestration | One VM with Docker Compose is enough at 50–200 users. Revisit Kubernetes only if multi-node high availability becomes a hard requirement. |
| Reverse proxy and HTTPS | Caddy on the host or as a container: automatic Let's Encrypt, forwarding to `127.0.0.1:8000`. Route only `/api`, never `/metrics`. Send `X-Forwarded-For`, and enable uvicorn `--proxy-headers` with `--forwarded-allow-ips` set to the proxy address. Rate limiting and audit IPs then see real clients. |
| Scaling | Add API containers rather than uvicorn workers, and move the rate limiter to Redis at that point. Workers can be scaled directly (`SKIP LOCKED`). |
| Backups and DR | Provider snapshots plus point-in-time recovery, with a nightly `pg_dump` copied off-site. Rehearse a restore quarterly. |
| Rollback | Images are tagged `APP_VERSION`; redeploy the previous tag. Migrations should be backwards-compatible (expand, then contract), so an older image works with a newer schema. |
| Graceful shutdown | api: uvicorn `--timeout-graceful-shutdown 20`, `stop_grace_period: 30s`. worker: finishes its current job on SIGTERM, `stop_grace_period: 60s`. |
| Health-based restart | `restart: unless-stopped` plus health checks. Liveness never depends on the database, so a DB outage does not cause restart storms. |
| Log retention | Docker rotation (50 MB per container) and Loki's 7 days. Raise `retention_period` if compliance requires it. |

---

## 9. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `Bind for 127.0.0.1:8000 failed: port is already allocated` | Another stack (for example peedhee's kong) uses 8000 | Set `API_HOST_PORT=8010` in the workspace-root `.env`, then `docker compose --env-file ../.env up -d` |
| Same error for 5432, 3000 or 9090 | Port in use | Change `DB_HOST_PORT`, `GRAFANA_HOST_PORT` or `PROMETHEUS_HOST_PORT` |
| `migrate` exits 1: `password authentication failed` | `POSTGRES_PASSWORD` differs from the one the existing volume was created with | Put the original password in the workspace-root `.env`, or change it inside the database (§7) |
| `required variable POSTGRES_PASSWORD is missing` | Shared `.env` is missing or incomplete | `cp .env.example ../.env` and fill it in |
| `api` stays `starting` or `unhealthy` | Ready returns 503 | `curl localhost:8000/api/v1/health/ready`: `database: unreachable` means check `docker compose --env-file ../.env logs db`; `migrations: pending` means check `docker compose --env-file ../.env logs migrate` |
| `worker` unhealthy, readiness says `worker: stale` | Worker loop stuck or the database is down | `docker compose --env-file ../.env logs --tail=100 worker`, look for `db.unavailable` |
| A job stuck `retrying` or `dead` | The handler keeps failing | `GET /api/v1/system/jobs?status=dead` shows `last_error`. Follow the job's `request_id` in the logs. |
| No email arrives (dev) | | Open http://localhost:8025. Look for `SMTP not configured` in the worker logs. |
| Grafana panels empty | Monitoring profile started before the api and worker produced data, or a target is down | Prometheus → Status → Targets. Dashboard "Scrape targets" panel. |
| Container CPU and memory panels empty | cAdvisor cannot read cgroups on this host | Process-memory panels still work. Check `docker compose --env-file ../.env logs cadvisor`. |
| `docker pull` errors: `TLS handshake timeout`, `server gave HTTP response to HTTPS client` | Network or proxy interfering with Docker Hub (seen on this machine) | Retry. Once images are cached, builds need no registry access. |
| Code change not picked up (Windows) | File events do not cross bind mounts | Polling is enabled. If needed: `docker compose --env-file ../.env restart api worker` |
| Tests refuse to run: `does not contain 'test'` | `TEST_DATABASE_URL` points at a non-disposable database | Use `field_service_test` (`test_backend.* postgres`) |
