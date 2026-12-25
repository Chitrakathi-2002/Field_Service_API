"""Infrastructure tests against the *running* Docker stack.

    docker compose --env-file ../.env --profile test run --rm infra-tests
    docker compose --env-file ../.env --profile monitoring --profile test run --rm infra-tests
                                                                    # + monitoring checks

Skipped unless INFRA_BASE_URL is set (it is, inside the infra-tests container). They seed the
development accounts (idempotent), enqueue diagnostic jobs, and restart/stop the `db` container
to prove persistence and recovery. They never delete volumes. Development stacks only.
"""

import json
import os
import subprocess
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import pytest

BASE = os.getenv("INFRA_BASE_URL")
pytestmark = pytest.mark.skipif(not BASE, reason="INFRA_BASE_URL not set (run in infra-tests)")

API = f"{BASE}/api/v1" if BASE else ""
MAILPIT = os.getenv("MAILPIT_URL", "http://mailpit:8025")
PROMETHEUS = os.getenv("PROMETHEUS_URL", "http://prometheus:9090")
GRAFANA = os.getenv("GRAFANA_URL", "http://grafana:3000")
LOKI = os.getenv("LOKI_URL", "http://loki:3100")
DB, API_C, WORKER = "field-service-db", "field-service-api", "field-service-worker"


# ---------------------------------------------------------------- helpers


def docker(*args: str, check: bool = True) -> str:
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120)
    if check and result.returncode != 0:
        raise AssertionError(f"docker {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def container_state(name: str) -> dict[str, Any]:
    return json.loads(docker("inspect", "--format", "{{json .State}}", name))


def wait_for(predicate: Callable[[], Any], timeout: float, interval: float = 1.0, what: str = ""):
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        try:
            last = predicate()
            if last:
                return last
        except (httpx.HTTPError, AssertionError, KeyError, ValueError) as exc:
            last = exc
        time.sleep(interval)
    raise AssertionError(f"Timed out after {timeout}s waiting for {what or predicate}: {last!r}")


def wait_healthy(name: str, timeout: float = 90) -> None:
    wait_for(
        lambda: container_state(name).get("Health", {}).get("Status") == "healthy",
        timeout,
        what=f"{name} healthy",
    )


@pytest.fixture(scope="module")
def http() -> httpx.Client:
    with httpx.Client(timeout=10) as client:
        yield client


@pytest.fixture(scope="module")
def seeded() -> None:
    docker("exec", API_C, "python", "-m", "scripts.seed_dev")


def _login(http: httpx.Client, email_env: str, password_env: str) -> dict[str, str]:
    res = http.post(
        f"{API}/auth/login",
        json={"email": os.environ[email_env], "password": os.environ[password_env]},
    )
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['data']['access_token']}"}


@pytest.fixture(scope="module")
def admin_h(http: httpx.Client, seeded: None) -> dict[str, str]:
    return _login(http, "INFRA_ADMIN_EMAIL", "INFRA_ADMIN_PASSWORD")


@pytest.fixture(scope="module")
def exec_h(http: httpx.Client, seeded: None) -> dict[str, str]:
    return _login(http, "INFRA_EXEC_EMAIL", "INFRA_EXEC_PASSWORD")


def get_job(http: httpx.Client, admin_h: dict[str, str], job_id: str) -> dict[str, Any]:
    res = http.get(f"{API}/system/jobs/{job_id}", headers=admin_h)
    assert res.status_code == 200, res.text
    return res.json()["data"]


# ---------------------------------------------------------------- 1-4: containers healthy


@pytest.mark.parametrize("name", [DB, API_C, WORKER, "field-service-mailpit"])
def test_core_containers_are_running_and_healthy(name: str) -> None:
    state = container_state(name)
    assert state["Running"], f"{name} is not running"
    assert state.get("Health", {}).get("Status") == "healthy", f"{name}: {state.get('Health')}"


def test_migrate_job_completed_successfully() -> None:
    state = container_state("field-service-migrate")
    assert state["Status"] == "exited" and state["ExitCode"] == 0, state


# ---------------------------------------------------------------- 5-8: api, db, migrations


def test_api_is_ready_with_database_migrations_and_worker(http: httpx.Client) -> None:
    def ready() -> dict | None:
        body = http.get(f"{API}/health/ready").json()
        return (
            body
            if body["checks"] == {"database": "ok", "migrations": "ok", "worker": "ok"}
            else None
        )

    body = wait_for(ready, 60, what="readiness all ok")
    assert body["status"] == "ok"
    assert http.get(f"{API}/health/live").json() == {"status": "ok"}


def test_migrations_are_at_head() -> None:
    current = docker("exec", API_C, "alembic", "current")
    assert "(head)" in current, current


def test_responses_carry_request_ids(http: httpx.Client) -> None:
    res = http.get(f"{API}/health", headers={"X-Request-ID": "infra-check-1"})
    assert res.headers["x-request-id"] == "infra-check-1"


# ---------------------------------------------------------------- 9-10: auth and roles


def test_authentication_and_role_based_access(
    http: httpx.Client, admin_h: dict[str, str], exec_h: dict[str, str]
) -> None:
    assert http.get(f"{API}/auth/me").status_code == 401
    assert (
        http.get(f"{API}/auth/me", headers=exec_h).json()["data"]["role"] == "field_sales_executive"
    )

    assert http.get(f"{API}/users", headers=exec_h).status_code == 403
    assert http.get(f"{API}/system/jobs", headers=exec_h).status_code == 403
    assert http.get(f"{API}/users", headers=admin_h).status_code == 200

    bad = http.post(
        f"{API}/auth/login", json={"email": os.environ["INFRA_EXEC_EMAIL"], "password": "wrong-1"}
    )
    assert bad.status_code == 401


# ---------------------------------------------------------------- 11: worker processes jobs


def _mail_count(http: httpx.Client, to: str) -> int:
    res = http.get(f"{MAILPIT}/api/v1/search", params={"query": f"to:{to}"})
    res.raise_for_status()
    return res.json()["messages_count"]


def test_worker_delivers_password_reset_email_once(http: httpx.Client, seeded: None) -> None:
    to = os.environ["INFRA_EXEC_EMAIL"]
    before = _mail_count(http, to)

    for _ in range(2):  # a double click must not send two emails
        res = http.post(f"{API}/auth/forgot-password", json={"email": to})
        assert res.status_code == 202
    wait_for(lambda: _mail_count(http, to) > before, 45, what="reset email in Mailpit")
    time.sleep(3)
    assert _mail_count(http, to) == before + 1


# ---------------------------------------------------------------- 12: scheduler


def test_scheduler_fires_heartbeat_jobs(http: httpx.Client, admin_h: dict[str, str]) -> None:
    def fired() -> bool:
        res = http.get(
            f"{API}/system/jobs",
            headers=admin_h,
            params={"job_type": "system.scheduler_heartbeat", "status": "succeeded"},
        )
        return res.json()["meta"]["total"] >= 1

    wait_for(fired, 90, interval=3, what="a succeeded scheduler heartbeat job")


# ---------------------------------------------------------------- 13: failures are visible


def test_failed_job_is_retried_dead_lettered_and_logged(
    http: httpx.Client, admin_h: dict[str, str]
) -> None:
    rid = f"infra-{uuid.uuid4().hex[:10]}"
    res = http.post(
        f"{API}/system/jobs/test",
        headers={**admin_h, "X-Request-ID": rid},
        json={"fail": True, "max_attempts": 2},
    )
    assert res.status_code == 202, res.text
    job = res.json()["data"]
    assert job["correlation_id"] == rid

    dead = wait_for(
        lambda: (j := get_job(http, admin_h, job["id"]))["status"] == "dead" and j,
        90,
        interval=2,
        what="test job dead-lettered",
    )
    assert dead["attempts"] == 2
    assert "Deliberate failure" in dead["last_error"]

    lines = [
        json.loads(line)
        for line in docker("logs", "--since", "5m", WORKER).splitlines()
        if line.startswith("{")
    ]
    mine = [entry for entry in lines if entry.get("job_id") == job["id"]]
    assert any(e["level"] == "WARNING" and e.get("outcome") == "retrying" for e in mine), mine
    final = [e for e in mine if e["level"] == "ERROR" and e.get("outcome") == "dead"]
    assert final, mine
    assert final[0]["request_id"] == rid  # traceable from the HTTP request into the job
    assert final[0]["service"] == "worker"
    assert "RuntimeError" in final[0]["error"]["type"]


def test_logs_are_json_and_contain_no_secrets(http: httpx.Client, seeded: None) -> None:
    password = os.environ["INFRA_EXEC_PASSWORD"]
    http.post(
        f"{API}/auth/login", json={"email": os.environ["INFRA_EXEC_EMAIL"], "password": password}
    )
    raw = docker("logs", "--since", "10m", API_C) + docker("logs", "--since", "10m", WORKER)
    assert password not in raw
    assert "Bearer ey" not in raw
    app_lines = [line for line in raw.splitlines() if line.startswith("{")]
    assert app_lines, "no JSON log lines"
    sample = json.loads(app_lines[-1])
    assert {"timestamp", "level", "service", "environment", "logger", "message"} <= set(sample)


# ---------------------------------------------------------------- 14-15: persistence, recovery


def test_data_survives_database_container_restart(
    http: httpx.Client, admin_h: dict[str, str]
) -> None:
    created = http.post(f"{API}/system/jobs/test", headers=admin_h, json={"fail": False})
    job_id = created.json()["data"]["id"]

    docker("restart", DB)
    wait_healthy(DB)
    wait_for(lambda: http.get(f"{API}/health/ready").status_code == 200, 60, what="api ready")

    assert get_job(http, admin_h, job_id)["id"] == job_id


def test_services_recover_from_a_database_outage_without_restarting(
    http: httpx.Client, admin_h: dict[str, str]
) -> None:
    api_started = container_state(API_C)["StartedAt"]
    worker_started = container_state(WORKER)["StartedAt"]

    docker("stop", DB)
    try:
        wait_for(lambda: http.get(f"{API}/health/ready").status_code == 503, 30, what="ready=503")
        assert http.get(f"{API}/health/live").status_code == 200  # process still alive
        time.sleep(5)
    finally:
        docker("start", DB)

    wait_healthy(DB)
    wait_for(lambda: http.get(f"{API}/health/ready").status_code == 200, 60, what="api ready")
    # The worker is processing again: a new job completes.
    job_id = http.post(f"{API}/system/jobs/test", headers=admin_h, json={}).json()["data"]["id"]
    wait_for(
        lambda: get_job(http, admin_h, job_id)["status"] == "succeeded", 60, what="job after outage"
    )
    wait_healthy(WORKER, timeout=60)
    assert container_state(API_C)["StartedAt"] == api_started, "api restarted instead of recovering"
    assert container_state(WORKER)["StartedAt"] == worker_started, "worker restarted"


# ---------------------------------------------------------------- monitoring (profile)


def _monitoring_up() -> bool:
    try:
        return httpx.get(f"{PROMETHEUS}/-/ready", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


monitoring = pytest.mark.skipif(not BASE or not _monitoring_up(), reason="monitoring profile off")


@monitoring
@pytest.mark.parametrize("job", ["api", "worker", "postgres", "loki", "alloy", "grafana"])
def test_prometheus_scrapes_target(http: httpx.Client, job: str) -> None:
    def up() -> bool:
        res = http.get(f"{PROMETHEUS}/api/v1/query", params={"query": f'up{{job="{job}"}}'})
        result = res.json()["data"]["result"]
        return bool(result) and result[0]["value"][1] == "1"

    wait_for(up, 60, interval=3, what=f"{job} target up")


@monitoring
def test_grafana_has_the_provisioned_dashboard(http: httpx.Client) -> None:
    auth = (os.environ.get("GRAFANA_ADMIN_USER", "admin"), os.environ["GRAFANA_ADMIN_PASSWORD"])
    assert http.get(f"{GRAFANA}/api/dashboards/uid/foo").status_code == 401  # no anonymous access
    res = http.get(f"{GRAFANA}/api/dashboards/uid/field-service-overview", auth=auth)
    assert res.status_code == 200, res.text
    assert res.json()["dashboard"]["title"] == "Field Service: Overview"


@monitoring
def test_loki_has_logs_for_a_request_id(http: httpx.Client) -> None:
    rid = f"infra-loki-{uuid.uuid4().hex[:8]}"
    http.get(f"{API}/auth/me", headers={"X-Request-ID": rid})  # 401: logged as security.denied

    def found() -> bool:
        res = http.get(
            f"{LOKI}/loki/api/v1/query_range",
            params={"query": f'{{project="salesapp"}} | request_id="{rid}"', "limit": 10},
        )
        return bool(res.json()["data"]["result"])

    wait_for(found, 60, interval=3, what="log lines in Loki")
