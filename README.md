# `Field_Service_API` — FIELD SERVICE Backend

**`Field_Service_API`** is the authoritative Python / FastAPI backend for the **FIELD SERVICE** (Field Sales & Field Service Management) application.

It acts as the **central application brain**, owning all authentication, Role-Based Access Control (RBAC), team data isolation, business logic, database operations, and audit logging.

---

## 0. Quick start (Docker)

```bash
cp .env.example ../.env          # workspace root; set POSTGRES_PASSWORD, JWT_SECRET_KEY, GRAFANA_ADMIN_PASSWORD
docker compose --env-file ../.env up -d --build      # db, migrate, api, worker (+ Mailpit in development)
docker compose --env-file ../.env ps                 # all healthy
docker compose --env-file ../.env exec api python -m scripts.seed_dev      # development accounts
docker compose --env-file ../.env exec api pytest -v                       # tests
docker compose --env-file ../.env --profile monitoring up -d               # Prometheus, Grafana, Loki
```

API docs: http://localhost:8000/docs · Mail: http://localhost:8025 · Grafana: http://localhost:3000.
Everything else (architecture, logs, metrics, infrastructure tests, backup/restore, production, troubleshooting) is in **[INFRASTRUCTURE.md](INFRASTRUCTURE.md)**.

---

## 1. Repository Role & Interconnection

The **FIELD SERVICE** platform is split into two interconnected repositories plus a managed PostgreSQL database:

```text
┌─────────────────────────────┐
│      Field_Service_App      │  Flutter Frontend (Android, iOS, Web, Windows)
│  (Presentation Layer Only)  │  • Sends JWT Bearer requests over HTTPS/REST
└──────────────┬──────────────┘
               │  REST API (/api/v1/*)
               ▼
┌─────────────────────────────┐
│      Field_Service_API      │  ◀── THIS REPOSITORY (FastAPI Backend)
│  (Auth, RBAC, Logic & DB)   │  • Verifies JWT & enforces 3-role + team isolation
└──────────────┬──────────────┘
               │  SQLAlchemy Async + Alembic
               ▼
┌─────────────────────────────┐
│    Supabase PostgreSQL      │  Primary Relational Database
│  (or SQLite for local dev)  │  • Stores users, teams, customers, visits, leads, billing
└─────────────────────────────┘
```

- **Connected Frontend Repository:** [`Field_Service_App`](https://github.com/Chitrakathi-2002/Field_Service_App)
- **Security Boundary:** `Field_Service_App` never connects directly to Supabase or stores database credentials. All privileged operations, role checks, and data queries go through `Field_Service_API`.

---

## 2. Three-Role RBAC & Team Isolation

| Role | Scope & Responsibilities |
|---|---|
| **`SALES_ADMINISTRATOR`** | Organization-wide access: provision users, activate/deactivate accounts, create teams, assign supervisors & executives, view all customers/visits/leads/billing, and review audit logs. |
| **`SALES_SUPERVISOR`** | Strictly isolated to their **assigned team**: view team members, monitor team customers/visits/leads/invoices, approve/reject team expense claims (cannot self-approve), and review team complaints. |
| **`FIELD_SALES_EXECUTIVE`** | Strictly isolated to their **own assigned records**: manage assigned customers, log visits & follow-ups, manage leads & sample trials, create invoices/payments, submit expense claims, and log complaints. |

---

## 3. Tech Stack & Key Features

- **Framework:** Python 3.11+, FastAPI, Pydantic v2, `pydantic-settings`
- **Database & Migrations:** SQLAlchemy 2.0 (Async), `asyncpg` (Supabase PostgreSQL), Alembic
- **Security:** Argon2 password hashing (`pwdlib`), PyJWT access & refresh tokens, centralized `.env` validation (`app/core/config.py`), immutable `audit_logs`
- **Implemented Modules:**
  - Authentication (`/api/v1/auth/login`, `/refresh` (rotating, reuse-detected), `/logout`, `/me`, `/change-password`, `/register` (creates a *pending* account), `/forgot-password`, `/reset-password`)
  - Admin User & Team Management (`/api/v1/users`, `/users/{id}/approve`, `/users/{id}/reject`, `/api/v1/teams`, `/teams/my-team`, `/teams/my-teams`, `DELETE /teams/{id}/members/{user_id}`)
  - Role-Scoped Dashboard (`/api/v1/dashboard`)
  - Field Operations (`/api/v1/customers`, `/products`, `/visits`, `/follow-ups`, `/leads`, `/sample-trials`)
  - Billing, Expenses & Complaints (`/api/v1/invoices`, `/payments`, `/expenses`, `/complaints`)
  - Health: `/api/v1/health` (liveness) and `/api/v1/health/ready` (checks the database, 503 if unreachable)

### Security & data-safety rules (M1)

- **Row-level scope** comes from one place, `app/core/scope.py` (`DataScope`). Admin: everything. Supervisor: every team where `teams.supervisor_id` is them (a supervisor may lead several teams). Executive: records they own. List endpoints filter by it; detail endpoints return 403 outside it.
- **Sessions:** access tokens last 15 min; refresh tokens rotate on each use and are stored hashed by id in `refresh_tokens`. Reusing a rotated token revokes all of that user's sessions. Password change/reset, deactivation and role change also revoke sessions.
- **Login protection:** per-account lockout after `LOGIN_MAX_FAILED_ATTEMPTS` failures for `LOGIN_LOCKOUT_MINUTES`, plus a per-IP rate limit on login/register/forgot/reset. The limiter is in-process memory: with more than one API worker each worker counts separately.
- **Self-registration** never grants access: the account stays `pending` until an admin approves it and picks the role and team. Duplicate emails get the same response as new ones (no account enumeration).
- **Customers are archived, not deleted.** Admins can hard-delete only a customer with no invoices, payments or complaints; those FKs are `RESTRICT`. Moving an executive to another team moves their active customers, open leads and scheduled follow-ups with them (`transfer_records`, default true).
- **Payments** can be partial (`partial` status); collection cannot exceed the amount due.
- **Business dates** ("today" on dashboards) use `BUSINESS_TIMEZONE` (default `Asia/Kolkata`); timestamps are stored in UTC.

---

## 4. Project Documentation

- **[INFRASTRUCTURE.md](INFRASTRUCTURE.md)**: Docker stack, health, logging, monitoring, background jobs, infrastructure tests, backup/restore, production and troubleshooting.
- **[RUN_GUIDE.md](RUN_GUIDE.md)** — Step-by-step setup (Supabase PostgreSQL & local SQLite), seeding, running `uvicorn`, `pytest`, `ruff`, and troubleshooting.
- **[FOLDER_STRUCTURE.md](FOLDER_STRUCTURE.md)** — Modular layered architecture, folder responsibilities, and guide to adding new modules.
- **[database_schema.sql](database_schema.sql)** — Hand-written schema overview. It is a reference only and predates M1; the Alembic migrations in `alembic/versions/` are authoritative.
