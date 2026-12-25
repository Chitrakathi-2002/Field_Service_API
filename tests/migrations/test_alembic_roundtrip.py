"""Alembic migrations must apply, match the ORM models, and fully reverse.

Runs only when TEST_MIGRATIONS_DATABASE_URL points at an empty, disposable PostgreSQL
database (it drops everything). Example:
    docker run -d --name fs_pg_test -e POSTGRES_PASSWORD=postgres -p 55432:5432 postgres:16-alpine
    TEST_MIGRATIONS_DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:55432/postgres
"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

URL = os.getenv("TEST_MIGRATIONS_DATABASE_URL")
ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(not URL, reason="TEST_MIGRATIONS_DATABASE_URL not set")


def _alembic(*args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DATABASE_URL": URL or ""}
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


def test_upgrade_check_downgrade_upgrade() -> None:
    for step in (("upgrade", "head"), ("check",), ("downgrade", "base"), ("upgrade", "head")):
        result = _alembic(*step)
        assert result.returncode == 0, f"alembic {' '.join(step)} failed:\n{result.stderr}"


def _sql(*statements: str) -> list:
    """Run statements in one transaction; the rows of the last one."""

    async def go() -> list:
        engine = create_async_engine(URL or "")
        try:
            async with engine.begin() as conn:
                for statement in statements:
                    result = await conn.execute(text(statement))
                return list(result.all()) if result.returns_rows else []
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_past_collections_become_receipts() -> None:
    """0007: every past part of a payment gets its own day, and the parts add up to the total."""
    for step in (("downgrade", "base"), ("upgrade", "0006_premium_features")):
        result = _alembic(*step)
        assert result.returncode == 0, result.stderr

    user, customer = uuid4(), uuid4()
    pays = {name: uuid4() for name in ("parts", "old", "unknown", "wrong", "open")}
    collected = {"parts": 500, "old": 900, "unknown": 250, "wrong": 100, "open": 0}
    now = "'2026-12-01T00:00Z'"
    statements = [
        "INSERT INTO users (id, name, email, mobile, password_hash, role, created_at, updated_at)"
        f" VALUES ('{user}', 'A', 'a@example.com', '1', 'x', 'field_sales_executive', {now},"
        f" {now})",
        "INSERT INTO customers (id, company_name, contact_person, mobile, segment, location, city,"
        " created_at, updated_at) VALUES"
        f" ('{customer}', 'C', 'P', '1', 'dealer', 'L', 'Pune', {now}, {now})",
    ]
    for name, pay in pays.items():
        statements += [
            "INSERT INTO invoices (id, invoice_number, customer_id, user_id, invoice_date,"
            " total_amount, created_at, updated_at) VALUES"
            f" ('{pay}', '{name}', '{customer}', '{user}', '2026-12-01', 1000, {now}, {now})",
            "INSERT INTO payments (id, customer_id, invoice_id, user_id, due_amount,"
            " payment_terms, due_date, status, collected_amount, collected_date, created_at,"
            f" updated_at) VALUES ('{pay}', '{customer}', '{pay}', '{user}', 1000, 'net',"
            f" '2026-12-31', 'partial', {collected[name]}, '2026-12-10T06:00Z', {now}, {now})",
        ]
    trail = [
        ("parts", 200, "2026-12-08T19:00Z"),  # 00:30 on 9 Dec in India
        ("parts", 300, "2026-12-10T06:00Z"),
        ("old", 400, "2026-12-10T06:00Z"),  # 500 came in before the trail starts
        ("wrong", 150, "2026-12-10T06:00Z"),  # more than was ever collected
    ]
    statements += [
        "INSERT INTO audit_logs (id, actor_user_id, action, entity_type, entity_id, new_values,"
        f" created_at) VALUES ('{uuid4()}', '{user}', 'PAYMENT_COLLECTED', 'payment',"
        f" '{pays[name]}', '{{\"amount\": \"{amount}.00\"}}', '{at}')"
        for name, amount, at in trail
    ]
    zeros = ", ".join(["0"] * 11)
    statements += [
        "INSERT INTO daily_user_metrics (user_id, day, visits, verified_visits,"
        " new_customers, leads_created, leads_won, leads_lost, pipeline_value, revenue_invoiced,"
        " followups_done, followups_overdue, late_minutes, collections, distance_km,"
        f" duty_minutes, computed_at) VALUES ('{user}', '2026-12-{day:02}', {zeros},"
        f" {money}, 0, 900, {now})"
        for day, money in ((8, 0), (9, 0), (10, 1750))
    ]
    statements += [
        "INSERT INTO attendance (id, user_id, work_date, status, check_in_at, worked_minutes,"
        f" late_minutes, created_at, updated_at) VALUES ('{uuid4()}', '{user}',"
        f" '2026-12-{day:02}', 'present', '2026-12-{day:02}T04:00Z', {worked}, 0, {now}, {now})"
        for day, worked in ((9, "NULL"), (10, 900))
    ]
    _sql(*statements)

    result = _alembic("upgrade", "head")
    assert result.returncode == 0, result.stderr

    receipts = _sql(
        "SELECT i.invoice_number, r.amount, r.is_opening, r.collected_by IS NOT NULL"
        " FROM payment_receipts r JOIN invoices i ON i.id = r.payment_id"
        " ORDER BY 1, r.received_at, 3"
    )
    assert [(n, int(a), o, c) for n, a, o, c in receipts] == [
        ("old", 400, False, True),
        ("old", 500, True, False),
        ("parts", 200, False, True),
        ("parts", 300, False, True),
        ("unknown", 250, True, False),
        ("wrong", 100, True, False),
    ]
    stored = _sql("SELECT day, collections, duty_minutes FROM daily_user_metrics ORDER BY day")
    assert [(d.day, int(money), minutes) for d, money, minutes in stored] == [
        (8, 0, 900),
        (9, 200, 0),
        (10, 1550, 900),
    ]
