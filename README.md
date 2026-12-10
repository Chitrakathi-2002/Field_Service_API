# `Field_Service_API` — FIELD SERVICE Backend

**`Field_Service_API`** is the authoritative Python / FastAPI backend for the **FIELD SERVICE** (Field Sales & Field Service Management) application.

It acts as the **central application brain**, owning all authentication, Role-Based Access Control (RBAC), team data isolation, business logic, database operations, and audit logging.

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
  - Authentication (`/api/v1/auth/login`, `/refresh`, `/me`, `/change-password`)
  - Admin User & Team Management (`/api/v1/users`, `/api/v1/teams`, `/teams/my-team`)
  - Role-Scoped Dashboard (`/api/v1/dashboard`)
  - Field Operations (`/api/v1/customers`, `/products`, `/visits`, `/follow-ups`, `/leads`, `/sample-trials`)
  - Billing, Expenses & Complaints (`/api/v1/invoices`, `/payments`, `/expenses`, `/complaints`)

---

## 4. Project Documentation

- **[RUN_GUIDE.md](RUN_GUIDE.md)** — Step-by-step setup (Supabase PostgreSQL & local SQLite), seeding, running `uvicorn`, `pytest`, `ruff`, and troubleshooting.
- **[FOLDER_STRUCTURE.md](FOLDER_STRUCTURE.md)** — Modular layered architecture, folder responsibilities, and guide to adding new modules.
- **[database_schema.sql](database_schema.sql)** — Complete PostgreSQL schema reference showing implemented vs. planned tables.
