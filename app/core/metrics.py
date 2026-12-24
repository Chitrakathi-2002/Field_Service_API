"""Prometheus metrics for the API and the worker.

Metrics are served by ``prometheus_client``'s own HTTP server on a *separate, internal* port
(``METRICS_PORT``), never on the public API port. In Docker that port is not published and the
reverse proxy does not route it, so only Prometheus on the internal network can scrape it.

Each container runs a single process (one uvicorn worker), so the default registry is correct;
scale by adding containers, not uvicorn workers.
"""

import logging

from prometheus_client import Counter, Gauge, Histogram, Info, start_http_server

logger = logging.getLogger(__name__)

APP_INFO = Info("field_service_app", "Build and runtime information")

HTTP_REQUESTS = Counter(
    "field_service_http_requests_total",
    "HTTP requests by method, route template and status code",
    ["method", "route", "status"],
)
HTTP_LATENCY = Histogram(
    "field_service_http_request_duration_seconds",
    "HTTP request latency by route template",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
HTTP_IN_FLIGHT = Gauge("field_service_http_requests_in_flight", "Requests being processed")

DB_POOL_CHECKED_OUT = Gauge(
    "field_service_db_pool_checked_out", "Database connections currently in use"
)
DB_POOL_SIZE = Gauge("field_service_db_pool_size", "Configured database pool size")
DB_UP = Gauge("field_service_db_up", "1 if the last database check succeeded, else 0")

JOBS_PROCESSED = Counter(
    "field_service_jobs_processed_total",
    "Background jobs finished, by type and outcome (succeeded, retrying, dead)",
    ["job_type", "outcome"],
)
JOB_DURATION = Histogram(
    "field_service_job_duration_seconds",
    "Background job run time by type",
    ["job_type"],
    buckets=(0.05, 0.1, 0.5, 1, 2.5, 5, 10, 30, 60, 300),
)
JOBS_IN_QUEUE = Gauge(
    "field_service_jobs_in_queue", "Background jobs by status (sampled by the worker)", ["status"]
)
SCHEDULE_LAST_SUCCESS = Gauge(
    "field_service_schedule_last_trigger_timestamp_seconds",
    "Unix time a schedule last enqueued its job",
    ["schedule"],
)
WORKER_HEARTBEAT = Gauge(
    "field_service_worker_heartbeat_timestamp_seconds", "Unix time of the worker's last heartbeat"
)


def observe_request(method: str, route: str, status: int, duration: float) -> None:
    HTTP_REQUESTS.labels(method, route, str(status)).inc()
    HTTP_LATENCY.labels(method, route).observe(duration)


def bind_pool_metrics(engine) -> None:  # noqa: ANN001 - AsyncEngine, avoid import cycle
    """Expose pool usage via callbacks (evaluated at scrape time)."""
    pool = engine.sync_engine.pool
    if hasattr(pool, "checkedout"):
        DB_POOL_CHECKED_OUT.set_function(pool.checkedout)
    if hasattr(pool, "size"):
        DB_POOL_SIZE.set_function(pool.size)


_started = False


def start_metrics_server(port: int | None, *, service: str, version: str, environment: str) -> None:
    global _started
    APP_INFO.info({"service": service, "version": version, "environment": environment})
    if not port or _started:
        return
    start_http_server(port, addr="0.0.0.0")  # noqa: S104 - container-internal port
    _started = True
    logger.info("Metrics endpoint listening", extra={"metrics_port": port})
