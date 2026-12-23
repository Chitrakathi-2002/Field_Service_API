# `Field_Service_API` — Run & Troubleshooting Guide

This guide explains how to set up, connect **Supabase PostgreSQL**, seed, run, and troubleshoot the **Field Service API** (Python / FastAPI) with **expected command outputs** at every step.

> **Recommended: run everything in Docker.** `docker compose --env-file ../.env up -d --build` starts PostgreSQL, migrations, the API, the background worker and Mailpit; see **[INFRASTRUCTURE.md](INFRASTRUCTURE.md)** for commands, health, logs, monitoring and tests. The steps below run the API directly on your machine instead. Note that background jobs (e.g. password-reset emails) need the worker: `python -m app.worker`.

---

## 1. Prerequisites

- **Python 3.11+** (tested with Python 3.14)
- **Supabase Project** (PostgreSQL database) — *or SQLite (`aiosqlite`) for offline local testing*

> **Security Rule:** Keep database credentials, JWT secrets, SMTP passwords, and storage keys in the shared workspace-root `.env`. The Flutter launcher forwards only `API_BASE_URL`, `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, and `APP_ENV`; never add backend secrets to the Flutter build.

---

## 2. Initial Setup & Database Configuration

Open PowerShell in `Field_Service_API/`:

### Step 1: Install Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"
```
**Expected Output (short):**
```text
Successfully installed fastapi-... sqlalchemy-... asyncpg-... alembic-... field-service-api-0.1.0
```

### Step 2: Create the shared workspace `.env` from `.env.example`
```powershell
Copy-Item .env.example ..\.env
```

### Step 3: Configure Database in the shared `.env`

- **Option A — Supabase PostgreSQL (Recommended):**
  In your Supabase Dashboard → **Project Settings → Database → Connection string (URI)**, copy your host/password and set `DATABASE_URL` in `..\.env` using `postgresql+asyncpg://`:
  ```env
  APP_ENV=development
  DATABASE_URL=postgresql+asyncpg://postgres:<YOUR_DB_PASSWORD>@db.<YOUR_PROJECT_REF>.supabase.co:5432/postgres
  ```
  *(If using Supabase's Session Pooler on IPv4 networks, use `postgresql+asyncpg://postgres.<PROJECT_REF>:<PASSWORD>@aws-0-<REGION>.pooler.supabase.com:5432/postgres`.)*

- **Option B — Quick Offline Local Testing (SQLite):**
  ```env
  DATABASE_URL=sqlite+aiosqlite:///./field_service_dev.db
  ```

### Step 4: Configure CORS in the shared `.env` (Required for Flutter Web / Chrome)
```env
CORS_ORIGINS=http://localhost:8080,http://127.0.0.1:8080,http://localhost:3000
```

---

## 3. Run Migrations (Supabase PostgreSQL) & Seed Data

### Step 1: Apply Alembic Migrations (When using Supabase / PostgreSQL)
```powershell
.\.venv\Scripts\alembic.exe upgrade head
```
**Expected Output (short):**
```text
INFO  [alembic.runtime.migration] Running upgrade  -> 0001_initial_foundation
INFO  [alembic.runtime.migration] Running upgrade 0001_initial_foundation -> 0002_field_operations
INFO  [alembic.runtime.migration] Running upgrade 0002_field_operations -> 0003_billing_and_complaints
```

### Step 2: Seed Test Accounts (All 3 Roles)
```powershell
.\.venv\Scripts\python.exe scripts\seed_dev.py
```
**Expected Output (short):**
```text
Seeded 3 test accounts, products, and sample customer successfully!
```
*(If already seeded, it prints: `Seed data already exists.`)*

| Role | Email | Password |
|---|---|---|
| **Sales Administrator** | `admin@fieldservice.com` | `Admin@123` |
| **Sales Supervisor** | `supervisor@fieldservice.com` | `Supervisor@123` |
| **Field Sales Executive** | `exec@fieldservice.com` | `Exec@123` |

---

## 4. Start the Backend Server

### For Emulator, Chrome, or Windows Desktop
```powershell
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000 --reload
```
**Expected Output (short):**
```text
INFO:     Started server process [12345]
INFO:     Waiting for application startup.
INFO:     Application startup complete.
INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)
```

### For USB-Connected Physical Phone (Using LAN IP)
```powershell
.\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000 --reload
```
**Expected Output:** Same as above, showing `Uvicorn running on http://0.0.0.0:8000`.

### Verify Backend is Alive
Open `http://127.0.0.1:8000/api/v1/health` in a browser or run:
```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
```
**Expected Output:**
```text
status : ok
```
- **Swagger API Docs:** `http://127.0.0.1:8000/docs`

---

## 5. Run Linter & Automated Tests

```powershell
.\.venv\Scripts\ruff.exe check .
```
**Expected Output:** `All checks passed!`

```powershell
.\.venv\Scripts\pytest.exe -v
```
By default the suite runs on an in-memory SQLite database (fast, no setup). The PostgreSQL migration round-trip test is skipped unless configured.

### Running the suite against PostgreSQL (recommended before a release)

SQLite does not enforce everything PostgreSQL does (enum types, `RESTRICT` foreign keys, row locks). To run the same tests on PostgreSQL, point two **empty, disposable** databases at the suite. Both are dropped and recreated by the tests, so never use a real database:

With the Docker stack running, use the stack's own database server. The script creates the disposable databases `field_service_test` and `field_service_test_migrations` if missing; the development database is never touched:

```powershell
powershell -File infrastructure\scripts\test_backend.ps1 -Postgres
```

To run from the host venv instead, point the variables at those databases on the published port. The suite refuses any database whose name does not contain `test`:

```powershell
$env:TEST_DATABASE_URL = "postgresql+asyncpg://postgres:<password>@127.0.0.1:5432/field_service_test"
$env:TEST_MIGRATIONS_DATABASE_URL = "postgresql+asyncpg://postgres:<password>@127.0.0.1:5432/field_service_test_migrations"
.\.venv\Scripts\pytest.exe -v
```

`TEST_MIGRATIONS_DATABASE_URL` enables `tests/migrations/test_alembic_roundtrip.py`: upgrade to head, check the ORM matches the migrated schema (no drift), downgrade to base, upgrade again.

### New settings in M1 (see `.env.example`)

| Setting | Default | Purpose |
|---|---|---|
| `ACCESS_TOKEN_EXPIRE_MINUTES` | 15 | Access-token lifetime (was 60) |
| `PASSWORD_RESET_TOKEN_MINUTES` | 15 | Reset link/code lifetime |
| `LOGIN_MAX_FAILED_ATTEMPTS` / `LOGIN_LOCKOUT_MINUTES` | 5 / 15 | Account lockout |
| `RATE_LIMIT_ENABLED`, `RATE_LIMIT_LOGIN_PER_MINUTE`, `RATE_LIMIT_PUBLIC_PER_MINUTE` | true, 10, 5 | Per-IP limits on public auth endpoints |
| `BUSINESS_TIMEZONE` | Asia/Kolkata | What "today" means for dashboards |
| `PUBLIC_APP_URL` | — | Base URL used in password-reset emails |
| `SMTP_*` | — | Outgoing mail. If unset, emails are not sent; only subject and recipient are logged |

After pulling M1, run `alembic upgrade head` (adds migration `0004_m1_foundation`).

---

## 6. Common Issues & Solutions

| Issue | Cause | Solution |
|---|---|---|
| `Connection timed out` or `Network unreachable` to Supabase | ISP/PC lacks IPv6 for `db.<ref>.supabase.co` | Switch `DATABASE_URL` to Supabase **Session Pooler** (IPv4) from Supabase Dashboard → Connect |
| `password authentication failed` on Supabase | Wrong password or unescaped special characters (`@`, `#`, `%`) | URL-encode special characters in password (e.g. `@` → `%40`) or reset DB password in Supabase |
| `Port 8000 is already in use` / `[Errno 10048]` | Another `uvicorn` process is running | Run `Get-Process -Name uvicorn,python | Stop-Process` or use `--port 8001` |
| `CORS error` when testing on Chrome | Browser origin missing from `CORS_ORIGINS` | Add exact origin (e.g. `http://localhost:8080`) to `.env` `CORS_ORIGINS` and restart `uvicorn` |
| `Connection refused` from Android Emulator | App called `127.0.0.1` instead of `10.0.2.2` | Ensure `Field_Service_App` uses `http://10.0.2.2:8000/api/v1` (default) |
| `ValidationError` on startup in `staging`/`production` | Weak `JWT_SECRET_KEY` or SQLite URL used | Set a 32+ char `JWT_SECRET_KEY` and Supabase `postgresql+asyncpg://...` URL in `.env` |
