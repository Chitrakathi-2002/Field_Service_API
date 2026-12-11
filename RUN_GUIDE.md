# `Field_Service_API` — Run & Troubleshooting Guide

This guide explains how to set up, connect **Supabase PostgreSQL**, seed, run, and troubleshoot the **Field Service API** (Python / FastAPI) with **expected command outputs** at every step.

---

## 1. Prerequisites

- **Python 3.11+** (tested with Python 3.14)
- **Supabase Project** (PostgreSQL database) — *or SQLite (`aiosqlite`) for offline local testing*

> **Security Rule:** All Supabase database credentials (`DATABASE_URL`) and storage keys must stay **only** in `Field_Service_API/.env`. Never place Supabase URLs or keys in `Field_Service_App`.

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

### Step 2: Create `.env` from `.env.example`
```powershell
Copy-Item .env.example .env
```

### Step 3: Configure Database in `.env`

- **Option A — Supabase PostgreSQL (Recommended):**
  In your Supabase Dashboard → **Project Settings → Database → Connection string (URI)**, copy your host/password and set `DATABASE_URL` in `.env` using `postgresql+asyncpg://`:
  ```env
  APP_ENV=development
  DATABASE_URL=postgresql+asyncpg://postgres:<YOUR_DB_PASSWORD>@db.<YOUR_PROJECT_REF>.supabase.co:5432/postgres
  ```
  *(If using Supabase's Session Pooler on IPv4 networks, use `postgresql+asyncpg://postgres.<PROJECT_REF>:<PASSWORD>@aws-0-<REGION>.pooler.supabase.com:5432/postgres`.)*

- **Option B — Quick Offline Local Testing (SQLite):**
  ```env
  DATABASE_URL=sqlite+aiosqlite:///./field_service_dev.db
  ```

### Step 4: Configure CORS in `.env` (Required for Flutter Web / Chrome)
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

To create or reset only the three login accounts (including their Argon2
password hashes), run:
```powershell
.\.venv\Scripts\python.exe scripts\seed_login_accounts.py
```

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
**Expected Output (short):**
```text
collected 17 items
...
============================= 17 passed in ~10s ==============================
```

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
