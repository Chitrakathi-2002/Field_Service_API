# ruff: noqa: E501  (PromQL expressions read better unwrapped)
"""Generate infrastructure/monitoring/grafana/dashboards/field-service-overview.json.

    python infrastructure/scripts/build_dashboard.py

Kept as code so panels stay consistent and reviewable; commit the generated JSON too.
"""

import json
from pathlib import Path

PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}
OUT = (
    Path(__file__).resolve().parents[1]
    / "monitoring/grafana/dashboards/field-service-overview.json"
)

panels: list[dict] = []
_id = 0
_y = 0


def _next_id() -> int:
    global _id
    _id += 1
    return _id


def row(title: str) -> None:
    global _y
    panels.append(
        {
            "id": _next_id(),
            "type": "row",
            "title": title,
            "collapsed": False,
            "gridPos": {"h": 1, "w": 24, "x": 0, "y": _y},
            "panels": [],
        }
    )
    _y += 1


def panel(
    kind: str,
    title: str,
    targets: list[dict],
    *,
    x: int,
    w: int,
    h: int = 8,
    unit: str | None = None,
    desc: str = "",
    options: dict | None = None,
    field_config: dict | None = None,
    ds: dict = PROM,
) -> dict:
    defaults: dict = {}
    if unit:
        defaults["unit"] = unit
    if field_config:
        defaults.update(field_config)
    p = {
        "id": _next_id(),
        "type": kind,
        "title": title,
        "description": desc,
        "datasource": ds,
        "gridPos": {"h": h, "w": w, "x": x, "y": _y},
        "targets": [{"refId": chr(65 + i), "datasource": ds, **t} for i, t in enumerate(targets)],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": options or {},
    }
    panels.append(p)
    return p


def advance(h: int = 8) -> None:
    global _y
    _y += h


def q(expr: str, legend: str = "", instant: bool = False, fmt: str | None = None) -> dict:
    t = {"expr": expr, "legendFormat": legend}
    if instant:
        t["instant"] = True
        t["range"] = False
    if fmt:
        t["format"] = fmt
    return t


UP_MAPPING = {
    "mappings": [
        {
            "type": "value",
            "options": {
                "0": {"text": "DOWN", "color": "red"},
                "1": {"text": "UP", "color": "green"},
            },
        }
    ],
    "thresholds": {
        "mode": "absolute",
        "steps": [{"color": "red", "value": None}, {"color": "green", "value": 1}],
    },
    "color": {"mode": "thresholds"},
}

# ---------------------------------------------------------------- services
row("Services: which are running, which are unhealthy")
panel(
    "stat",
    "Scrape targets",
    [q("up", "{{service}}", instant=True)],
    x=0,
    w=16,
    h=5,
    desc="UP = Prometheus can reach the service's metrics endpoint.",
    field_config=UP_MAPPING,
    options={
        "colorMode": "background",
        "graphMode": "none",
        "textMode": "value_and_name",
        "reduceOptions": {"calcs": ["lastNotNull"]},
    },
)
panel(
    "stat",
    "Worker heartbeat age",
    [q("time() - max(field_service_worker_heartbeat_timestamp_seconds)", instant=True)],
    x=16,
    w=4,
    h=5,
    unit="s",
    desc="Seconds since the background worker last reported. Above 120s = worker stuck/down.",
    field_config={
        "thresholds": {
            "mode": "absolute",
            "steps": [
                {"color": "green", "value": None},
                {"color": "orange", "value": 60},
                {"color": "red", "value": 120},
            ],
        },
        "color": {"mode": "thresholds"},
    },
    options={"colorMode": "background", "graphMode": "none"},
)
panel(
    "stat",
    "Database",
    [q("min(pg_up)", instant=True)],
    x=20,
    w=4,
    h=5,
    desc="PostgreSQL as seen by postgres-exporter.",
    field_config=UP_MAPPING,
    options={"colorMode": "background", "graphMode": "none"},
)
advance(5)

# ---------------------------------------------------------------- API traffic
row("API traffic and errors")
panel(
    "timeseries",
    "Requests per second by status",
    [
        q(
            "sum by (status) (rate(field_service_http_requests_total[$__rate_interval]))",
            "{{status}}",
        )
    ],
    x=0,
    w=8,
    unit="reqps",
)
panel(
    "timeseries",
    "Latency p50 / p95 / p99",
    [
        q(
            "histogram_quantile(0.5, sum by (le) (rate(field_service_http_request_duration_seconds_bucket[$__rate_interval])))",
            "p50",
        ),
        q(
            "histogram_quantile(0.95, sum by (le) (rate(field_service_http_request_duration_seconds_bucket[$__rate_interval])))",
            "p95",
        ),
        q(
            "histogram_quantile(0.99, sum by (le) (rate(field_service_http_request_duration_seconds_bucket[$__rate_interval])))",
            "p99",
        ),
    ],
    x=8,
    w=8,
    unit="s",
)
panel(
    "timeseries",
    "Error rate (5xx share)",
    [
        q(
            'sum(rate(field_service_http_requests_total{status=~"5.."}[$__rate_interval])) / clamp_min(sum(rate(field_service_http_requests_total[$__rate_interval])), 0.001)',
            "5xx",
        ),
        q(
            'sum(rate(field_service_http_requests_total{status=~"4.."}[$__rate_interval])) / clamp_min(sum(rate(field_service_http_requests_total[$__rate_interval])), 0.001)',
            "4xx",
        ),
    ],
    x=16,
    w=8,
    unit="percentunit",
)
advance()
panel(
    "table",
    "Endpoints producing errors (last 1h)",
    [
        q(
            'sort_desc(sum by (method, route, status) (increase(field_service_http_requests_total{status=~"4..|5.."}[1h])) > 0)',
            instant=True,
            fmt="table",
        )
    ],
    x=0,
    w=12,
    h=9,
    desc="Route templates, never raw URLs (no ids or tokens).",
    options={"showHeader": True, "sortBy": [{"displayName": "Value", "desc": True}]},
)
panel(
    "table",
    "Slowest endpoints p95 (last 1h)",
    [
        q(
            "topk(10, histogram_quantile(0.95, sum by (le, method, route) (rate(field_service_http_request_duration_seconds_bucket[1h]))))",
            instant=True,
            fmt="table",
        )
    ],
    x=12,
    w=12,
    h=9,
    unit="s",
)
advance(9)

# ---------------------------------------------------------------- database
row("Database")
panel(
    "timeseries",
    "App connection pool in use",
    [
        q("field_service_db_pool_checked_out", "{{service}} in use"),
        q("field_service_db_pool_size", "{{service}} pool size"),
    ],
    x=0,
    w=8,
    desc="Connections the API/worker hold. Pinned at pool size = pool exhaustion.",
)
panel(
    "timeseries",
    "PostgreSQL connections",
    [q('sum(pg_stat_database_numbackends{datname!~"template.*"}) by (datname)', "{{datname}}")],
    x=8,
    w=8,
)
panel(
    "timeseries",
    "Database reachability from app",
    [q("field_service_db_up", "{{service}}")],
    x=16,
    w=8,
    desc="0 = the API/worker failed its last database check.",
    field_config={"min": 0, "max": 1},
)
advance()

# ---------------------------------------------------------------- jobs
row("Background jobs and scheduler")
panel(
    "timeseries",
    "Jobs finished by outcome",
    [
        q(
            "sum by (outcome) (increase(field_service_jobs_processed_total[$__rate_interval]))",
            "{{outcome}}",
        )
    ],
    x=0,
    w=8,
    desc="succeeded / retrying / dead. Any 'dead' needs attention.",
)
panel("timeseries", "Queue by status", [q("field_service_jobs_in_queue", "{{status}}")], x=8, w=8)
panel(
    "table",
    "Failed jobs by type (last 24h)",
    [
        q(
            'sum by (job_type, outcome) (increase(field_service_jobs_processed_total{outcome!="succeeded"}[24h])) > 0',
            instant=True,
            fmt="table",
        )
    ],
    x=16,
    w=8,
)
advance()
panel(
    "timeseries",
    "Job duration p95 by type",
    [
        q(
            "histogram_quantile(0.95, sum by (le, job_type) (rate(field_service_job_duration_seconds_bucket[$__rate_interval])))",
            "{{job_type}}",
        )
    ],
    x=0,
    w=12,
    unit="s",
)
panel(
    "stat",
    "Seconds since each schedule last fired",
    [
        q(
            "time() - field_service_schedule_last_trigger_timestamp_seconds",
            "{{schedule}}",
            instant=True,
        )
    ],
    x=12,
    w=12,
    unit="s",
    options={"graphMode": "none", "textMode": "value_and_name", "colorMode": "value"},
)
advance()

# ---------------------------------------------------------------- resources
row("Resources")
panel(
    "timeseries",
    "Container CPU (cores)",
    [
        q(
            'sum by (container_label_com_docker_compose_service) (rate(container_cpu_usage_seconds_total{container_label_com_docker_compose_service!=""}[$__rate_interval]))',
            "{{container_label_com_docker_compose_service}}",
        )
    ],
    x=0,
    w=8,
    desc="From cAdvisor. Empty if cAdvisor cannot read cgroups on this host.",
)
panel(
    "timeseries",
    "Container memory",
    [
        q(
            'sum by (container_label_com_docker_compose_service) (container_memory_working_set_bytes{container_label_com_docker_compose_service!=""})',
            "{{container_label_com_docker_compose_service}}",
        )
    ],
    x=8,
    w=8,
    unit="bytes",
)
panel(
    "timeseries",
    "API / worker process memory and CPU",
    [q('process_resident_memory_bytes{job=~"api|worker"}', "{{job}} RSS")],
    x=16,
    w=8,
    unit="bytes",
    desc="From the processes themselves; works without cAdvisor.",
)
advance()

# ---------------------------------------------------------------- logs
row("Logs")
panel(
    "logs",
    "Errors and warnings (all services)",
    [{"expr": '{project="salesapp", level=~"ERROR|WARNING"}', "queryType": "range"}],
    x=0,
    w=24,
    h=10,
    ds=LOKI,
    options={
        "showTime": True,
        "wrapLogMessage": True,
        "sortOrder": "Descending",
        "enableLogDetails": True,
    },
)
advance(10)
panel(
    "logs",
    "Follow one request id across api and worker",
    [{"expr": '{project="salesapp"} | request_id = "$request_id"', "queryType": "range"}],
    x=0,
    w=24,
    h=10,
    ds=LOKI,
    desc="Paste a request id (X-Request-ID header or error response) into the variable above.",
    options={
        "showTime": True,
        "wrapLogMessage": True,
        "sortOrder": "Ascending",
        "enableLogDetails": True,
    },
)
advance(10)

dashboard = {
    "uid": "field-service-overview",
    "title": "Field Service: Overview",
    "tags": ["field-service"],
    "timezone": "browser",
    "schemaVersion": 39,
    "version": 1,
    "editable": False,
    "refresh": "30s",
    "time": {"from": "now-1h", "to": "now"},
    "templating": {
        "list": [
            {
                "name": "request_id",
                "type": "textbox",
                "label": "Request id",
                "query": "",
                "current": {"text": "", "value": ""},
            }
        ]
    },
    "panels": panels,
}

OUT.write_text(json.dumps(dashboard, indent=2) + "\n", encoding="utf-8")
print(f"wrote {OUT} ({len(panels)} panels)")
