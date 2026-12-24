"""Alembic migrations must apply, match the ORM models, and fully reverse.

Runs only when TEST_MIGRATIONS_DATABASE_URL points at an empty, disposable PostgreSQL
database (it drops everything). Example:
    docker run -d --name fs_pg_test -e POSTGRES_PASSWORD=postgres -p 55432:5432 postgres:16-alpine
    TEST_MIGRATIONS_DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:55432/postgres
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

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
