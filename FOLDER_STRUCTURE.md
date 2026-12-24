# `Field_Service_API` — Architecture & Folder Structure Guide

This document defines the modular, layered architecture and reusable folder structure for **`Field_Service_API`** (Python / FastAPI / PostgreSQL). It is designed to keep business logic, security, and data access cleanly separated, scalable across all three roles (`SALES_ADMINISTRATOR`, `SALES_SUPERVISOR`, `FIELD_SALES_EXECUTIVE`), and easy for developers to extend.

---

## 1. How the Application Is Managed

### Core Architectural Flow
```text
HTTP Request
  └──▶ FastAPI Router (app/api/v1/endpoints/*)
         │  Validates request schema (Pydantic v2) & enforces RBAC dependencies
         ▼
       Service Layer (app/services/*)
         │  Executes business rules, transaction boundaries, ownership/team checks, & audit logging
         ▼
       Repository Layer (app/repositories/*)
         │  Executes scoped SQLAlchemy 2.0 async queries (tenant/team/owner filters)
         ▼
       Database (PostgreSQL + Alembic Migrations)
```

### Key Management Principles
1. **Backend as Single Source of Truth:** All authentication, role verification, team isolation, calculations, and state transitions happen on the server.
2. **Strict Role & Team Isolation:**
   - `SALES_ADMINISTRATOR`: Organization-wide access.
   - `SALES_SUPERVISOR`: Strictly scoped to their assigned `team_id` and its members' records.
   - `FIELD_SALES_EXECUTIVE`: Strictly scoped to their own (`user_id` / `assigned_user_id`) records.
3. **Zero Trust on Client Claims:** Roles and team IDs are never trusted from request payloads or client headers; `get_current_user` always loads the live user record from PostgreSQL.
4. **Reusability First:** Cross-cutting concerns (pagination, error envelopes, JWT handling, RBAC dependencies, audit logging, base repository helpers) live in `app/core/`, `app/schemas/common.py`, and `app/repositories/base.py` so feature modules stay small and consistent.

---

## 2. Folder & File Structure

> **Legend:** `[Phase 1]` = Implemented & verified | `[Planned]` = Target Phase 2–5 modules

```text
Field_Service_API/
├── app/
│   ├── __init__.py
│   ├── main.py                              # [Phase 1] FastAPI app factory, CORS, middleware, exception handlers
│   │
│   ├── core/                                # [Reusable] Cross-cutting infrastructure & security
│   │   ├── __init__.py
│   │   ├── config.py                        # [Phase 1] Pydantic BaseSettings (.env loader)
│   │   ├── database.py                      # [Phase 1] Async SQLAlchemy engine & get_db session dependency
│   │   ├── security.py                      # [Phase 1] Argon2 password hashing & PyJWT access/refresh tokens
│   │   ├── dependencies.py                  # [Phase 1] get_current_user & require_roles(...) RBAC guard
│   │   ├── exceptions.py                    # [Phase 1] Typed AppException hierarchy & JSON error handler
│   │   ├── logging.py                       # [Phase 1] Structured logging & X-Request-ID tracing middleware
│   │   └── rate_limit.py                    # [Planned] Rate limiting configuration for auth/sensitive endpoints
│   │
│   ├── models/                              # SQLAlchemy 2.0 ORM models (1 file per domain)
│   │   ├── __init__.py
│   │   ├── base.py                          # [Phase 1] DeclarativeBase & reusable UUIDTimestampMixin
│   │   ├── user.py                          # [Phase 1] UserRole enum, Territory, Team, User
│   │   ├── system.py                        # [Phase 1] AuditLog (and planned SalesConfig, Notification)
│   │   ├── customer.py                      # [Planned] Customer, Product
│   │   ├── visit.py                         # [Planned] Visit, FollowUp
│   │   ├── lead.py                          # [Planned] Lead, SampleTrial
│   │   ├── billing.py                       # [Planned] Invoice, InvoiceItem, Payment, ExpenseClaim
│   │   ├── complaint.py                     # [Planned] Complaint, ComplaintMedia, ComplaintComment
│   │   └── reporting.py                     # [Planned] EodReport, MarketIntel, SalesTarget, Dealer
│   │
│   ├── schemas/                             # Pydantic v2 DTOs (request validation & response serialization)
│   │   ├── __init__.py
│   │   ├── common.py                        # [Phase 1] ApiResponse, PaginatedResponse, PaginationMeta, MessageResponse
│   │   ├── auth.py                          # [Phase 1] LoginRequest, RefreshTokenRequest, ChangePasswordRequest, TokenResponse
│   │   ├── user.py                          # [Phase 1] UserSummary, UserProfileUpdate
│   │   └── <feature>.py                     # [Planned] Feature-specific Create/Update/Response schemas
│   │
│   ├── repositories/                        # Pure data-access layer (SQLAlchemy queries + scoping)
│   │   ├── __init__.py
│   │   ├── base.py                          # [Planned] Reusable pagination, sorting, and team/owner query helpers
│   │   ├── user_repository.py               # [Phase 1] User queries & updates
│   │   ├── audit_repository.py              # [Phase 1] AuditLog persistence
│   │   └── <feature>_repository.py          # [Planned] Domain-specific queries
│   │
│   ├── services/                            # Business logic, transactions, RBAC ownership, & orchestration
│   │   ├── __init__.py
│   │   ├── auth_service.py                  # [Phase 1] Login, token refresh, password change + audit trail
│   │   ├── audit_service.py                 # [Phase 1] Reusable audit event recorder
│   │   └── <feature>_service.py             # [Planned] Domain workflows & transaction commits
│   │
│   ├── jobs/                                # Background jobs (PostgreSQL queue): queue, registry, handlers, scheduler
│   ├── worker.py                            # Worker process: runs jobs + schedules (python -m app.worker)
│   │
│   └── api/
│       └── v1/
│           ├── router.py                    # [Phase 1] Aggregates all v1 routers under /api/v1
│           └── endpoints/
│               ├── health.py                # [Phase 1] GET /api/v1/health
│               ├── auth.py                  # [Phase 1] /auth/login, /refresh, /me, /change-password
│               ├── users.py                 # [Planned] Admin user & role management
│               ├── teams.py                 # [Planned] Team creation, supervisor/exec assignment
│               ├── dashboard.py             # [Planned] Role-scoped dashboard KPIs
│               ├── customers.py             # [Planned] Customer CRUD
│               ├── visits.py                # [Planned] Visits, journey plans, follow-ups
│               ├── leads.py                 # [Planned] Lead pipeline & sample trials
│               ├── invoices.py              # [Planned] Invoices & PDF generation
│               ├── payments.py              # [Planned] Receivables & collections
│               ├── expenses.py              # [Planned] Expense claims & approvals
│               ├── complaints.py            # [Planned] Complaints, media & comments
│               ├── reports.py               # [Planned] EOD reports, market intel, targets & analytics
│               └── notifications.py         # [Planned] User notifications
│
├── alembic/                                 # Database schema migrations (mandatory for all schema changes)
│   ├── env.py                               # [Phase 1] Async Alembic environment
│   └── versions/
│       └── 0001_initial_foundation.py       # [Phase 1] territories, teams, users, audit_logs
│
├── tests/
│   ├── conftest.py                          # [Phase 1] Async test client, in-memory test DB, seeded role fixtures
│   ├── unit/                                # [Planned] Pure unit tests for services & utilities
│   └── integration/
│       └── test_auth_and_rbac.py            # [Phase 1] Auth, token refresh, inactive user, & RBAC tests
│
├── .env.example                             # [Phase 1] Placeholder environment variables (never commit .env)
├── .gitignore                               # [Phase 1] Ignores .env, .venv, __pycache__, *.db
├── alembic.ini                              # [Phase 1] Alembic configuration
└── pyproject.toml                           # [Phase 1] Dependencies, pytest, and ruff lint/format rules
```

---

### Container infrastructure

`infrastructure/` holds the Dockerfile (`docker/`), monitoring configuration (`monitoring/`: Prometheus, Grafana, Loki, Alloy) and operational scripts (`scripts/`: start, backup, restore, test runners). The compose files live at the repository root. See [INFRASTRUCTURE.md](INFRASTRUCTURE.md).

---

## 3. Folder Responsibilities & Dependency Rules

| Folder | Why It Exists | Owns | Must NOT Contain | Allowed Dependencies |
|---|---|---|---|---|
| `app/core/` | Centralizes app-wide plumbing, security, and error handling | Env config, DB engine, JWT/Argon2, `get_current_user`, `require_roles`, logging, exceptions | Business domain logic (customers, leads, invoices) | Standard library, FastAPI, SQLAlchemy, `app/models/user.py` (for auth) |
| `app/models/` | Defines the relational database schema in Python | SQLAlchemy ORM tables, enums, relationships, mixins (`UUIDTimestampMixin`) | HTTP logic, Pydantic validation, business workflows | `sqlalchemy`, `app/models/base.py` |
| `app/schemas/` | Validates inputs and shapes API JSON responses | Pydantic v2 models, `ApiResponse[T]`, `PaginatedResponse[T]` | SQL queries, business rules, password hashing | `pydantic`, `app/models/` (enums only) |
| `app/repositories/` | Isolates SQL queries and enforces row-level scoping | `SELECT`/`INSERT`/`UPDATE` queries, pagination, team/owner `WHERE` filters | `HTTPException`, transaction `.commit()`, password hashing | `sqlalchemy`, `app/models/` |
| `app/services/` | Acts as the application brain and transaction manager | Business rules, cross-repo orchestration, IDOR checks, `audit.record()`, `session.commit()` | Raw SQL strings, FastAPI `Request`/`Response` objects | `app/core/`, `app/models/`, `app/schemas/`, `app/repositories/` |
| `app/api/v1/endpoints/` | Exposes versioned REST endpoints and OpenAPI docs | Route definitions, `Depends(require_roles(...))`, calling a single Service method | Direct DB queries (`db.execute`), business logic | `app/core/dependencies.py`, `app/schemas/`, `app/services/` |
| `alembic/` | Tracks every database schema change safely | Versioned `upgrade()` / `downgrade()` migration scripts | Application runtime code | `app/models/`, `app/core/config.py` |
| `tests/` | Verifies correctness, RBAC, and team isolation | Fixtures (`admin`, `supervisor`, `executive`), unit & integration tests | Production secrets or hardcoded external URLs | `app/` |

---

## 4. How to Add a New Feature Module (Reusable Blueprint)

When adding a new domain (e.g., `customers`):
1. **Model (`app/models/customer.py`):** Inherit `UUIDTimestampMixin, Base` and add foreign keys (`assigned_user_id`, `team_id`).
2. **Migration (`alembic/versions/`):** Generate and review a new Alembic migration (`alembic revision --autogenerate`).
3. **Schemas (`app/schemas/customer.py`):** Define `CustomerCreate`, `CustomerUpdate`, `CustomerResponse`, and reuse `ApiResponse` / `PaginatedResponse` from `app/schemas/common.py`.
4. **Repository (`app/repositories/customer_repository.py`):** Accept `current_user` or explicit `team_id` / `owner_id` scope parameters on every read/write query to prevent IDOR.
5. **Service (`app/services/customer_service.py`):** Implement business rules, verify ownership/team membership, record audit events via `AuditService`, and commit the transaction.
6. **Router (`app/api/v1/endpoints/customers.py`):** Guard routes with `Depends(require_roles(...))`, delegate to `CustomerService`, and register the router in `app/api/v1/router.py`.
7. **Tests (`tests/integration/test_customers.py`):** Test CRUD + **RBAC matrix** + **Team Isolation** (Supervisor A cannot read/modify Supervisor B's team data).
