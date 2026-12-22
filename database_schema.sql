-- ============================================================================
-- FIELD SERVICE API — COMPLETE POSTGRESQL DATABASE SCHEMA REFERENCE
-- ============================================================================
-- Authoritative runtime migrations are managed via Alembic (`alembic/versions/`).
-- This file documents the full target PostgreSQL schema and clearly marks
-- which tables are READY (implemented in ORM + Alembic) vs PLANNED (Phase 3-5).
--
-- READINESS STATUS SUMMARY:
--   [READY - Phase 1/2]  territories, teams, users, audit_logs
--   [PLANNED - Phase 3]  products, customers, visits, follow_ups, leads, sample_trials
--   [PLANNED - Phase 4]  invoices, invoice_items, payments, expense_claims,
--                        complaints, complaint_media, complaint_comments
--   [PLANNED - Phase 5]  dealers, dealer_achievements, market_intel, eod_reports,
--                        sales_targets, sales_configs, notifications
-- NOTE (M1): this file predates migration 0004_m1_foundation and is NOT kept in
-- sync. Use `alembic upgrade head` on an empty database (or `pg_dump --schema-only`
-- of one) for the real schema. M1 added: users.status / approved_by / approved_at /
-- rejection_reason / failed_login_attempts / locked_until / password_changed_at,
-- tables refresh_tokens, password_reset_tokens, team_assignment_history,
-- customers.archived_at, payment_status 'partial', RESTRICT on customer FKs from
-- invoices/payments/complaints, and indexes on all foreign-key columns.
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- ============================================================================
-- 1. ENUMS
-- ============================================================================

DO $$ BEGIN
    -- [READY - Phase 1]
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'user_role') THEN
        CREATE TYPE user_role AS ENUM (
            'sales_administrator',
            'sales_supervisor',
            'field_sales_executive'
        );
    END IF;

    -- [PLANNED - Phase 3+]
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'product_category') THEN
        CREATE TYPE product_category AS ENUM ('polyester', 'cotton', 'nylon', 'embroidery', 'other');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'customer_segment') THEN
        CREATE TYPE customer_segment AS ENUM ('garment', 'exporter', 'dealer', 'd2c');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'risk_level') THEN
        CREATE TYPE risk_level AS ENUM ('low', 'medium', 'high');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'visit_status') THEN
        CREATE TYPE visit_status AS ENUM ('pending', 'completed', 'skipped');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'follow_up_type') THEN
        CREATE TYPE follow_up_type AS ENUM ('call', 'visit', 'payment', 'complaint', 'sample');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'follow_up_status') THEN
        CREATE TYPE follow_up_status AS ENUM ('scheduled', 'done', 'cancelled');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'lead_status') THEN
        CREATE TYPE lead_status AS ENUM ('new', 'sample_given', 'trial_running', 'converted', 'lost');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'trial_status') THEN
        CREATE TYPE trial_status AS ENUM ('running', 'passed', 'failed');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'payment_status') THEN
        CREATE TYPE payment_status AS ENUM ('pending', 'collected', 'overdue');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'expense_category') THEN
        CREATE TYPE expense_category AS ENUM ('fuel', 'meals', 'lodging', 'client_entertainment', 'other');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'expense_status') THEN
        CREATE TYPE expense_status AS ENUM ('pending', 'approved', 'rejected');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'complaint_type') THEN
        CREATE TYPE complaint_type AS ENUM ('thread_breakage', 'colour_variation', 'oil_leakage', 'label_mismatch');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'complaint_status') THEN
        CREATE TYPE complaint_status AS ENUM ('logged', 'investigating', 'resolved', 'closed');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'media_type') THEN
        CREATE TYPE media_type AS ENUM ('photo', 'video');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'feedback_type') THEN
        CREATE TYPE feedback_type AS ENUM ('positive', 'complaint', 'suggestion');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'price_comparison') THEN
        CREATE TYPE price_comparison AS ENUM ('lower', 'higher', 'same');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'target_type') THEN
        CREATE TYPE target_type AS ENUM ('team', 'executive');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'notification_type') THEN
        CREATE TYPE notification_type AS ENUM ('payment', 'complaint', 'visit', 'lead', 'system');
    END IF;
END $$;

-- ============================================================================
-- 2. CORE IDENTITY, TEAMS & AUDIT [READY - Phase 1 & 2]
-- ============================================================================

-- [READY] Geographic sales territories
CREATE TABLE IF NOT EXISTS public.territories (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(100) NOT NULL UNIQUE,
    cluster VARCHAR(100) NOT NULL,
    zone VARCHAR(100) NOT NULL,
    region VARCHAR(100) NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- [READY] Sales teams (enforces supervisor-to-team isolation)
CREATE TABLE IF NOT EXISTS public.teams (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(120) NOT NULL UNIQUE,
    territory_id UUID REFERENCES public.territories(id) ON DELETE SET NULL,
    supervisor_id UUID, -- FK to users(id) added after users table
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- [READY] Authenticated users across the 3 RBAC roles
CREATE TABLE IF NOT EXISTS public.users (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(150) NOT NULL,
    email VARCHAR(150) NOT NULL UNIQUE,
    mobile VARCHAR(20) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    role user_role NOT NULL DEFAULT 'field_sales_executive',
    territory_id UUID REFERENCES public.territories(id) ON DELETE SET NULL,
    team_id UUID REFERENCES public.teams(id) ON DELETE SET NULL,
    region VARCHAR(100),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    last_login_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_users_email ON public.users(email);
CREATE INDEX IF NOT EXISTS ix_users_team_id ON public.users(team_id);

ALTER TABLE public.teams
    DROP CONSTRAINT IF EXISTS fk_teams_supervisor_id;
ALTER TABLE public.teams
    ADD CONSTRAINT fk_teams_supervisor_id
    FOREIGN KEY (supervisor_id) REFERENCES public.users(id) ON DELETE SET NULL;

-- [READY] Immutable audit trail for logins, role/team changes & approvals
CREATE TABLE IF NOT EXISTS public.audit_logs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    actor_user_id UUID REFERENCES public.users(id) ON DELETE SET NULL,
    actor_role VARCHAR(50),
    action VARCHAR(100) NOT NULL,
    entity_type VARCHAR(80) NOT NULL,
    entity_id VARCHAR(100),
    old_values JSONB,
    new_values JSONB,
    ip_address VARCHAR(64),
    request_id VARCHAR(64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_audit_logs_actor ON public.audit_logs(actor_user_id);
CREATE INDEX IF NOT EXISTS ix_audit_logs_action ON public.audit_logs(action);
CREATE INDEX IF NOT EXISTS ix_audit_logs_created_at ON public.audit_logs(created_at);

-- ============================================================================
-- 3. FIELD OPERATIONS: PRODUCTS, CUSTOMERS, VISITS, LEADS [PLANNED - Phase 3]
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.products (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    sku VARCHAR(50) NOT NULL UNIQUE,
    name VARCHAR(150) NOT NULL,
    category product_category NOT NULL,
    unit VARCHAR(20) NOT NULL DEFAULT 'cone',
    rate NUMERIC(12, 2) NOT NULL CHECK (rate >= 0),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public.customers (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    company_name VARCHAR(200) NOT NULL,
    contact_person VARCHAR(150) NOT NULL,
    mobile VARCHAR(20) NOT NULL,
    whatsapp VARCHAR(20),
    email VARCHAR(150),
    segment customer_segment NOT NULL,
    location VARCHAR(255) NOT NULL,
    city VARCHAR(100) NOT NULL,
    territory_id UUID REFERENCES public.territories(id) ON DELETE SET NULL,
    team_id UUID REFERENCES public.teams(id) ON DELETE SET NULL,
    assigned_user_id UUID REFERENCES public.users(id) ON DELETE SET NULL,
    risk_category risk_level NOT NULL DEFAULT 'low',
    status VARCHAR(50) NOT NULL DEFAULT 'clear',
    estimated_monthly_consumption NUMERIC(12, 2),
    consumption_unit VARCHAR(30),
    product_interest VARCHAR(100),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_customers_assigned_user ON public.customers(assigned_user_id);
CREATE INDEX IF NOT EXISTS ix_customers_team_id ON public.customers(team_id);

CREATE TABLE IF NOT EXISTS public.visits (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    customer_id UUID NOT NULL REFERENCES public.customers(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public.teams(id) ON DELETE SET NULL,
    visit_date DATE NOT NULL,
    visit_time TIME NOT NULL,
    location_lat NUMERIC(9, 6),
    location_lng NUMERIC(9, 6),
    check_in_at TIMESTAMPTZ,
    check_out_at TIMESTAMPTZ,
    geofence_verified BOOLEAN NOT NULL DEFAULT FALSE,
    visit_purpose VARCHAR(255) NOT NULL,
    meeting_person VARCHAR(150),
    discussion_summary TEXT,
    order_expected BOOLEAN NOT NULL DEFAULT FALSE,
    issues_raised BOOLEAN NOT NULL DEFAULT FALSE,
    issue_description TEXT,
    status visit_status NOT NULL DEFAULT 'pending',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_visits_user_date ON public.visits(user_id, visit_date);
CREATE INDEX IF NOT EXISTS ix_visits_team_date ON public.visits(team_id, visit_date);

CREATE TABLE IF NOT EXISTS public.follow_ups (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    customer_id UUID NOT NULL REFERENCES public.customers(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    assigned_to_user_id UUID NOT NULL REFERENCES public.users(id),
    team_id UUID REFERENCES public.teams(id) ON DELETE SET NULL,
    follow_up_type follow_up_type NOT NULL,
    scheduled_date DATE NOT NULL,
    scheduled_time TIME NOT NULL,
    reminder_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    reminder_offset_minutes INTEGER DEFAULT 60,
    notify_via VARCHAR(50)[] DEFAULT ARRAY['App Notification'],
    objective VARCHAR(255) NOT NULL,
    key_points TEXT,
    status follow_up_status NOT NULL DEFAULT 'scheduled',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public.leads (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    company_name VARCHAR(200) NOT NULL,
    contact_person VARCHAR(150) NOT NULL,
    phone VARCHAR(20) NOT NULL,
    segment customer_segment NOT NULL,
    territory_id UUID REFERENCES public.territories(id) ON DELETE SET NULL,
    team_id UUID REFERENCES public.teams(id) ON DELETE SET NULL,
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    estimated_monthly_consumption NUMERIC(12, 2),
    consumption_unit VARCHAR(30),
    deal_value NUMERIC(12, 2),
    notes TEXT,
    status lead_status NOT NULL DEFAULT 'new',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_leads_user_status ON public.leads(user_id, status);
CREATE INDEX IF NOT EXISTS ix_leads_team_status ON public.leads(team_id, status);

CREATE TABLE IF NOT EXISTS public.sample_trials (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    lead_id UUID REFERENCES public.leads(id) ON DELETE CASCADE,
    customer_id UUID REFERENCES public.customers(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public.teams(id) ON DELETE SET NULL,
    product_sku VARCHAR(50) NOT NULL REFERENCES public.products(sku),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    machine_rpm INTEGER,
    thread_tension VARCHAR(100),
    status trial_status NOT NULL DEFAULT 'running',
    feedback_notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT check_trial_target CHECK (
        (lead_id IS NOT NULL AND customer_id IS NULL)
        OR (lead_id IS NULL AND customer_id IS NOT NULL)
    )
);

-- ============================================================================
-- 4. BILLING, EXPENSES & COMPLAINTS [PLANNED - Phase 4]
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.invoices (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    invoice_number VARCHAR(50) NOT NULL UNIQUE,
    customer_id UUID NOT NULL REFERENCES public.customers(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public.teams(id) ON DELETE SET NULL,
    invoice_date DATE NOT NULL,
    total_amount NUMERIC(12, 2) NOT NULL CHECK (total_amount >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public.invoice_items (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    invoice_id UUID NOT NULL REFERENCES public.invoices(id) ON DELETE CASCADE,
    product_name VARCHAR(150) NOT NULL,
    product_sku VARCHAR(50) NOT NULL REFERENCES public.products(sku),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    rate NUMERIC(12, 2) NOT NULL CHECK (rate >= 0),
    amount NUMERIC(12, 2) NOT NULL CHECK (amount >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public.payments (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    customer_id UUID NOT NULL REFERENCES public.customers(id) ON DELETE CASCADE,
    invoice_id UUID NOT NULL REFERENCES public.invoices(id) ON DELETE CASCADE,
    user_id UUID REFERENCES public.users(id) ON DELETE SET NULL,
    team_id UUID REFERENCES public.teams(id) ON DELETE SET NULL,
    due_amount NUMERIC(12, 2) NOT NULL,
    payment_terms VARCHAR(50) NOT NULL,
    due_date DATE NOT NULL,
    status payment_status NOT NULL DEFAULT 'pending',
    collected_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    collected_date TIMESTAMPTZ,
    reminder_sent_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_payments_team_status ON public.payments(team_id, status, due_date);

CREATE TABLE IF NOT EXISTS public.expense_claims (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public.teams(id) ON DELETE SET NULL,
    category expense_category NOT NULL,
    amount NUMERIC(12, 2) NOT NULL CHECK (amount > 0.00),
    description TEXT NOT NULL,
    receipt_url TEXT,
    status expense_status NOT NULL DEFAULT 'pending',
    approved_by UUID REFERENCES public.users(id) ON DELETE SET NULL,
    approved_at TIMESTAMPTZ,
    rejection_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public.complaints (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    complaint_number VARCHAR(50) NOT NULL UNIQUE,
    customer_id UUID NOT NULL REFERENCES public.customers(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public.teams(id) ON DELETE SET NULL,
    invoice_id UUID REFERENCES public.invoices(id) ON DELETE SET NULL,
    product_sku VARCHAR(50) NOT NULL REFERENCES public.products(sku),
    batch_number VARCHAR(50) NOT NULL,
    complaint_type complaint_type NOT NULL,
    description TEXT NOT NULL,
    status complaint_status NOT NULL DEFAULT 'logged',
    is_escalated BOOLEAN NOT NULL DEFAULT FALSE,
    escalated_at TIMESTAMPTZ,
    resolution_notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public.complaint_media (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    complaint_id UUID NOT NULL REFERENCES public.complaints(id) ON DELETE CASCADE,
    file_url TEXT NOT NULL,
    file_type media_type NOT NULL,
    uploaded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public.complaint_comments (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    complaint_id UUID NOT NULL REFERENCES public.complaints(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    comment TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ============================================================================
-- 5. REPORTING, TARGETS, CONFIG & NOTIFICATIONS [PLANNED - Phase 5]
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.dealers (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    dealer_name VARCHAR(200) NOT NULL,
    location VARCHAR(255) NOT NULL,
    territory_id UUID REFERENCES public.territories(id) ON DELETE SET NULL,
    monthly_target NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public.dealer_achievements (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    dealer_id UUID NOT NULL REFERENCES public.dealers(id) ON DELETE CASCADE,
    month VARCHAR(20) NOT NULL,
    year INTEGER NOT NULL,
    achieved_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    is_eligible BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT unique_dealer_period UNIQUE (dealer_id, month, year)
);

CREATE TABLE IF NOT EXISTS public.market_intel (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public.teams(id) ON DELETE SET NULL,
    competitor_name VARCHAR(100),
    product_type VARCHAR(100),
    competitor_price NUMERIC(10, 2),
    price_comparison price_comparison,
    factory_name VARCHAR(200),
    location_text VARCHAR(255),
    factory_location_lat NUMERIC(9, 6),
    factory_location_lng NUMERIC(9, 6),
    industry_type VARCHAR(100),
    factory_size VARCHAR(50),
    dealer_name VARCHAR(200),
    feedback_type feedback_type,
    feedback_text TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public.eod_reports (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public.teams(id) ON DELETE SET NULL,
    report_date DATE NOT NULL,
    territory_id UUID REFERENCES public.territories(id) ON DELETE SET NULL,
    visits_completed INTEGER NOT NULL CHECK (visits_completed >= 0),
    orders_booked INTEGER NOT NULL CHECK (orders_booked >= 0),
    payments_collected NUMERIC(12, 2) NOT NULL CHECK (payments_collected >= 0.00),
    km_travelled NUMERIC(6, 2) NOT NULL CHECK (km_travelled >= 0.00),
    key_issues TEXT,
    tomorrow_priority TEXT,
    additional_notes TEXT,
    day_rating INTEGER CHECK (day_rating BETWEEN 1 AND 5),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT unique_user_date_report UNIQUE (user_id, report_date)
);

CREATE TABLE IF NOT EXISTS public.sales_targets (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    target_type target_type NOT NULL,
    team_id UUID REFERENCES public.teams(id) ON DELETE CASCADE,
    user_id UUID REFERENCES public.users(id) ON DELETE CASCADE,
    month INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    year INTEGER NOT NULL,
    target_amount NUMERIC(12, 2) NOT NULL CHECK (target_amount >= 0),
    achieved_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    created_by UUID REFERENCES public.users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public.sales_configs (
    key VARCHAR(100) PRIMARY KEY,
    value JSONB NOT NULL,
    description TEXT,
    updated_by UUID REFERENCES public.users(id) ON DELETE SET NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public.notifications (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    type notification_type NOT NULL,
    title VARCHAR(150) NOT NULL,
    message TEXT NOT NULL,
    reference_id UUID,
    reference_type VARCHAR(50),
    is_read BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
