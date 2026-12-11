-- ============================================================================
-- ROYAL THREADS -> FIELD SERVICE (fs-*) DATA-PRESERVING UPGRADE
--
-- Run this whole file in Supabase SQL Editor. It is intended for the legacy
-- Royal Threads schema in the supplied SQL attachment. It renames existing
-- tables (preserving rows, foreign keys, indexes, triggers and RLS), adds the
-- newer columns/tables, and removes the obsolete QC investigations flow.
-- It only drops the retired QC table and QC accounts with their dependent rows;
-- other application tables and accounts are preserved.
--
-- The fs-* physical table names are quoted because PostgreSQL treats hyphens
-- as operators in unquoted identifiers. Unprefixed compatibility views are
-- created at the end for the current API ORM mappings.
--
-- If both an old table and its fs-* counterpart already exist, this script
-- stops rather than guessing how to merge potentially different data.
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- Phase 1: create missing enum types and add labels needed by the new schema.
-- Keep legacy labels because existing RLS policies still compare against them.
DO $$
BEGIN
    IF to_regtype('public.user_role') IS NULL THEN
        CREATE TYPE public.user_role AS ENUM (
            'sales_administrator', 'sales_supervisor', 'field_sales_executive',
            'sales_exec', 'manager'
        );
    END IF;
    IF to_regtype('public.product_category') IS NULL THEN
        CREATE TYPE public.product_category AS ENUM ('polyester', 'cotton', 'nylon', 'embroidery', 'other');
    END IF;
    IF to_regtype('public.customer_segment') IS NULL THEN
        CREATE TYPE public.customer_segment AS ENUM ('garment', 'exporter', 'dealer', 'd2c');
    END IF;
    IF to_regtype('public.risk_level') IS NULL THEN
        CREATE TYPE public.risk_level AS ENUM ('low', 'medium', 'high');
    END IF;
    IF to_regtype('public.visit_status') IS NULL THEN
        CREATE TYPE public.visit_status AS ENUM ('pending', 'completed', 'skipped');
    END IF;
    IF to_regtype('public.follow_up_type') IS NULL THEN
        CREATE TYPE public.follow_up_type AS ENUM ('call', 'visit', 'payment', 'complaint', 'sample');
    END IF;
    IF to_regtype('public.follow_up_status') IS NULL THEN
        CREATE TYPE public.follow_up_status AS ENUM ('scheduled', 'done', 'cancelled');
    END IF;
    IF to_regtype('public.lead_status') IS NULL THEN
        CREATE TYPE public.lead_status AS ENUM ('new', 'sample_given', 'trial_running', 'converted', 'lost');
    END IF;
    IF to_regtype('public.trial_status') IS NULL THEN
        CREATE TYPE public.trial_status AS ENUM ('running', 'passed', 'failed');
    END IF;
    IF to_regtype('public.payment_status') IS NULL THEN
        CREATE TYPE public.payment_status AS ENUM ('pending', 'collected', 'overdue');
    END IF;
    IF to_regtype('public.expense_category') IS NULL THEN
        CREATE TYPE public.expense_category AS ENUM ('fuel', 'meals', 'lodging', 'client_entertainment', 'other');
    END IF;
    IF to_regtype('public.expense_status') IS NULL THEN
        CREATE TYPE public.expense_status AS ENUM ('pending', 'approved', 'rejected');
    END IF;
    IF to_regtype('public.complaint_type') IS NULL THEN
        CREATE TYPE public.complaint_type AS ENUM ('thread_breakage', 'colour_variation', 'oil_leakage', 'label_mismatch');
    END IF;
    IF to_regtype('public.complaint_status') IS NULL THEN
        CREATE TYPE public.complaint_status AS ENUM ('logged', 'investigating', 'resolved', 'closed');
    END IF;
    IF to_regtype('public.media_type') IS NULL THEN
        CREATE TYPE public.media_type AS ENUM ('photo', 'video');
    END IF;
    IF to_regtype('public.feedback_type') IS NULL THEN
        CREATE TYPE public.feedback_type AS ENUM ('positive', 'complaint', 'suggestion');
    END IF;
    IF to_regtype('public.price_comparison') IS NULL THEN
        CREATE TYPE public.price_comparison AS ENUM ('lower', 'higher', 'same');
    END IF;
    IF to_regtype('public.target_type') IS NULL THEN
        CREATE TYPE public.target_type AS ENUM ('team', 'executive');
    END IF;
    IF to_regtype('public.notification_type') IS NULL THEN
        CREATE TYPE public.notification_type AS ENUM ('payment', 'complaint', 'visit', 'lead', 'system');
    END IF;
END $$;

ALTER TYPE public.user_role ADD VALUE IF NOT EXISTS 'sales_administrator';
ALTER TYPE public.user_role ADD VALUE IF NOT EXISTS 'sales_supervisor';
ALTER TYPE public.user_role ADD VALUE IF NOT EXISTS 'field_sales_executive';
ALTER TYPE public.user_role ADD VALUE IF NOT EXISTS 'sales_exec';
ALTER TYPE public.user_role ADD VALUE IF NOT EXISTS 'manager';
ALTER TYPE public.product_category ADD VALUE IF NOT EXISTS 'other';

-- PostgreSQL requires enum additions to commit before the labels are used.
COMMIT;

BEGIN;

-- Rename existing Royal Threads tables without dropping their data.
DO $$
DECLARE
    mapping TEXT[][] := ARRAY[
        ARRAY['territories', 'fs-territories'],
        ARRAY['teams', 'fs-teams'],
        ARRAY['users', 'fs-users'],
        ARRAY['audit_logs', 'fs-audit_logs'],
        ARRAY['products', 'fs-products'],
        ARRAY['customers', 'fs-customers'],
        ARRAY['visits', 'fs-visits'],
        ARRAY['follow_ups', 'fs-follow_ups'],
        ARRAY['leads', 'fs-leads'],
        ARRAY['sample_trials', 'fs-sample_trials'],
        ARRAY['invoices', 'fs-invoices'],
        ARRAY['invoice_items', 'fs-invoice_items'],
        ARRAY['payments', 'fs-payments'],
        ARRAY['expense_claims', 'fs-expense_claims'],
        ARRAY['complaints', 'fs-complaints'],
        ARRAY['complaint_media', 'fs-complaint_media'],
        ARRAY['complaint_comments', 'fs-complaint_comments'],
        ARRAY['dealers', 'fs-dealers'],
        ARRAY['dealer_achievements', 'fs-dealer_achievements'],
        ARRAY['market_intel', 'fs-market_intel'],
        ARRAY['eod_reports', 'fs-eod_reports'],
        ARRAY['sales_targets', 'fs-sales_targets'],
        ARRAY['sales_configs', 'fs-sales_configs'],
        ARRAY['notifications', 'fs-notifications']
    ];
    pair TEXT[];
    old_kind TEXT;
    target_exists BOOLEAN;
BEGIN
    FOREACH pair SLICE 1 IN ARRAY mapping LOOP
        SELECT c.relkind::TEXT INTO old_kind
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = pair[1];

        IF old_kind IN ('r', 'p') THEN
            SELECT EXISTS (
                SELECT 1 FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = pair[2]
            ) INTO target_exists;

            IF target_exists THEN
                RAISE EXCEPTION 'Both public.% and public."%" exist. Merge/rename manually before rerunning; no data was changed by this check.', pair[1], pair[2];
            END IF;

            EXECUTE format('ALTER TABLE public.%I RENAME TO %I', pair[1], pair[2]);
        END IF;
    END LOOP;
END $$;

-- Create any target tables that did not exist in the old database.
CREATE TABLE IF NOT EXISTS public."fs-territories" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(100) NOT NULL UNIQUE,
    cluster VARCHAR(100) NOT NULL,
    zone VARCHAR(100) NOT NULL,
    region VARCHAR(100) NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public."fs-teams" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(120) NOT NULL UNIQUE,
    territory_id UUID REFERENCES public."fs-territories"(id) ON DELETE SET NULL,
    supervisor_id UUID, -- FK to users(id) added after users table
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public."fs-users" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(150) NOT NULL,
    email VARCHAR(150) NOT NULL UNIQUE,
    mobile VARCHAR(20) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    role user_role NOT NULL DEFAULT 'field_sales_executive',
    territory_id UUID REFERENCES public."fs-territories"(id) ON DELETE SET NULL,
    team_id UUID REFERENCES public."fs-teams"(id) ON DELETE SET NULL,
    region VARCHAR(100),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    last_login_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public."fs-audit_logs" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    actor_user_id UUID REFERENCES public."fs-users"(id) ON DELETE SET NULL,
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

CREATE TABLE IF NOT EXISTS public."fs-products" (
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

CREATE TABLE IF NOT EXISTS public."fs-customers" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    company_name VARCHAR(200) NOT NULL,
    contact_person VARCHAR(150) NOT NULL,
    mobile VARCHAR(20) NOT NULL,
    whatsapp VARCHAR(20),
    email VARCHAR(150),
    segment customer_segment NOT NULL,
    location VARCHAR(255) NOT NULL,
    city VARCHAR(100) NOT NULL,
    territory_id UUID REFERENCES public."fs-territories"(id) ON DELETE SET NULL,
    team_id UUID REFERENCES public."fs-teams"(id) ON DELETE SET NULL,
    assigned_user_id UUID REFERENCES public."fs-users"(id) ON DELETE SET NULL,
    risk_category risk_level NOT NULL DEFAULT 'low',
    status VARCHAR(50) NOT NULL DEFAULT 'clear',
    estimated_monthly_consumption NUMERIC(12, 2),
    consumption_unit VARCHAR(30),
    product_interest VARCHAR(100),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public."fs-visits" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    customer_id UUID NOT NULL REFERENCES public."fs-customers"(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public."fs-users"(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public."fs-teams"(id) ON DELETE SET NULL,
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

CREATE TABLE IF NOT EXISTS public."fs-follow_ups" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    customer_id UUID NOT NULL REFERENCES public."fs-customers"(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public."fs-users"(id) ON DELETE CASCADE,
    assigned_to_user_id UUID NOT NULL REFERENCES public."fs-users"(id),
    team_id UUID REFERENCES public."fs-teams"(id) ON DELETE SET NULL,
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

CREATE TABLE IF NOT EXISTS public."fs-leads" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    company_name VARCHAR(200) NOT NULL,
    contact_person VARCHAR(150) NOT NULL,
    phone VARCHAR(20) NOT NULL,
    segment customer_segment NOT NULL,
    territory_id UUID REFERENCES public."fs-territories"(id) ON DELETE SET NULL,
    team_id UUID REFERENCES public."fs-teams"(id) ON DELETE SET NULL,
    user_id UUID NOT NULL REFERENCES public."fs-users"(id) ON DELETE CASCADE,
    estimated_monthly_consumption NUMERIC(12, 2),
    consumption_unit VARCHAR(30),
    deal_value NUMERIC(12, 2),
    notes TEXT,
    status lead_status NOT NULL DEFAULT 'new',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public."fs-sample_trials" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    lead_id UUID REFERENCES public."fs-leads"(id) ON DELETE CASCADE,
    customer_id UUID REFERENCES public."fs-customers"(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public."fs-users"(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public."fs-teams"(id) ON DELETE SET NULL,
    product_sku VARCHAR(50) NOT NULL REFERENCES public."fs-products"(sku),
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

CREATE TABLE IF NOT EXISTS public."fs-invoices" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    invoice_number VARCHAR(50) NOT NULL UNIQUE,
    customer_id UUID NOT NULL REFERENCES public."fs-customers"(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public."fs-users"(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public."fs-teams"(id) ON DELETE SET NULL,
    invoice_date DATE NOT NULL,
    total_amount NUMERIC(12, 2) NOT NULL CHECK (total_amount >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public."fs-invoice_items" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    invoice_id UUID NOT NULL REFERENCES public."fs-invoices"(id) ON DELETE CASCADE,
    product_name VARCHAR(150) NOT NULL,
    product_sku VARCHAR(50) NOT NULL REFERENCES public."fs-products"(sku),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    rate NUMERIC(12, 2) NOT NULL CHECK (rate >= 0),
    amount NUMERIC(12, 2) NOT NULL CHECK (amount >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public."fs-payments" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    customer_id UUID NOT NULL REFERENCES public."fs-customers"(id) ON DELETE CASCADE,
    invoice_id UUID NOT NULL REFERENCES public."fs-invoices"(id) ON DELETE CASCADE,
    user_id UUID REFERENCES public."fs-users"(id) ON DELETE SET NULL,
    team_id UUID REFERENCES public."fs-teams"(id) ON DELETE SET NULL,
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

CREATE TABLE IF NOT EXISTS public."fs-expense_claims" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES public."fs-users"(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public."fs-teams"(id) ON DELETE SET NULL,
    category expense_category NOT NULL,
    amount NUMERIC(12, 2) NOT NULL CHECK (amount > 0.00),
    description TEXT NOT NULL,
    receipt_url TEXT,
    status expense_status NOT NULL DEFAULT 'pending',
    approved_by UUID REFERENCES public."fs-users"(id) ON DELETE SET NULL,
    approved_at TIMESTAMPTZ,
    rejection_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public."fs-complaints" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    complaint_number VARCHAR(50) NOT NULL UNIQUE,
    customer_id UUID NOT NULL REFERENCES public."fs-customers"(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public."fs-users"(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public."fs-teams"(id) ON DELETE SET NULL,
    invoice_id UUID REFERENCES public."fs-invoices"(id) ON DELETE SET NULL,
    product_sku VARCHAR(50) NOT NULL REFERENCES public."fs-products"(sku),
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

CREATE TABLE IF NOT EXISTS public."fs-complaint_media" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    complaint_id UUID NOT NULL REFERENCES public."fs-complaints"(id) ON DELETE CASCADE,
    file_url TEXT NOT NULL,
    file_type media_type NOT NULL,
    uploaded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public."fs-complaint_comments" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    complaint_id UUID NOT NULL REFERENCES public."fs-complaints"(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public."fs-users"(id) ON DELETE CASCADE,
    comment TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public."fs-dealers" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    dealer_name VARCHAR(200) NOT NULL,
    location VARCHAR(255) NOT NULL,
    territory_id UUID REFERENCES public."fs-territories"(id) ON DELETE SET NULL,
    monthly_target NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public."fs-dealer_achievements" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    dealer_id UUID NOT NULL REFERENCES public."fs-dealers"(id) ON DELETE CASCADE,
    month VARCHAR(20) NOT NULL,
    year INTEGER NOT NULL,
    achieved_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    is_eligible BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT unique_dealer_period UNIQUE (dealer_id, month, year)
);

CREATE TABLE IF NOT EXISTS public."fs-market_intel" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES public."fs-users"(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public."fs-teams"(id) ON DELETE SET NULL,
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

CREATE TABLE IF NOT EXISTS public."fs-eod_reports" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES public."fs-users"(id) ON DELETE CASCADE,
    team_id UUID REFERENCES public."fs-teams"(id) ON DELETE SET NULL,
    report_date DATE NOT NULL,
    territory_id UUID REFERENCES public."fs-territories"(id) ON DELETE SET NULL,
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

CREATE TABLE IF NOT EXISTS public."fs-sales_targets" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    target_type target_type NOT NULL,
    team_id UUID REFERENCES public."fs-teams"(id) ON DELETE CASCADE,
    user_id UUID REFERENCES public."fs-users"(id) ON DELETE CASCADE,
    month INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    year INTEGER NOT NULL,
    target_amount NUMERIC(12, 2) NOT NULL CHECK (target_amount >= 0),
    achieved_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    created_by UUID REFERENCES public."fs-users"(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public."fs-sales_configs" (
    key VARCHAR(100) PRIMARY KEY,
    value JSONB NOT NULL,
    description TEXT,
    updated_by UUID REFERENCES public."fs-users"(id) ON DELETE SET NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS public."fs-notifications" (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES public."fs-users"(id) ON DELETE CASCADE,
    type notification_type NOT NULL,
    title VARCHAR(150) NOT NULL,
    message TEXT NOT NULL,
    reference_id UUID,
    reference_type VARCHAR(50),
    is_read BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Remove the obsolete QC investigations table and any compatibility view from
-- a previous run. The QC investigation workflow is intentionally retired.
DO $$
DECLARE
    r RECORD;
BEGIN
    FOR r IN
        SELECT c.relname, c.relkind
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relname IN ('qc_investigations', 'fs-qc_investigations')
          AND c.relkind IN ('r', 'p', 'v', 'm')
        ORDER BY CASE c.relkind WHEN 'v' THEN 0 ELSE 1 END
    LOOP
        IF r.relkind = 'v' THEN
            EXECUTE format('DROP VIEW IF EXISTS public.%I CASCADE', r.relname);
        ELSIF r.relkind = 'm' THEN
            EXECUTE format('DROP MATERIALIZED VIEW IF EXISTS public.%I CASCADE', r.relname);
        ELSE
            EXECUTE format('DROP TABLE IF EXISTS public.%I CASCADE', r.relname);
        END IF;
    END LOOP;
END $$;

-- Add fields introduced by the newer API schema. Existing, legacy-only fields
-- such as days_overdue and last_purchase_date are kept.
ALTER TABLE public."fs-territories"
    ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE public."fs-users"
    ADD COLUMN IF NOT EXISTS team_id UUID,
    ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE public."fs-users" ALTER COLUMN role SET DEFAULT 'field_sales_executive'::public.user_role;
ALTER TABLE public."fs-users" ALTER COLUMN mobile TYPE VARCHAR(20);

ALTER TABLE public."fs-products"
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE public."fs-customers"
    ADD COLUMN IF NOT EXISTS team_id UUID,
    ADD COLUMN IF NOT EXISTS estimated_monthly_consumption NUMERIC(12, 2),
    ADD COLUMN IF NOT EXISTS consumption_unit VARCHAR(30),
    ADD COLUMN IF NOT EXISTS product_interest VARCHAR(100),
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE public."fs-customers" ALTER COLUMN mobile TYPE VARCHAR(20);
ALTER TABLE public."fs-customers" ALTER COLUMN whatsapp TYPE VARCHAR(20);

ALTER TABLE public."fs-visits"
    ADD COLUMN IF NOT EXISTS team_id UUID,
    ADD COLUMN IF NOT EXISTS check_in_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS check_out_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS geofence_verified BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE public."fs-follow_ups"
    ADD COLUMN IF NOT EXISTS team_id UUID,
    ADD COLUMN IF NOT EXISTS reminder_offset_minutes INTEGER DEFAULT 60,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE public."fs-leads"
    ADD COLUMN IF NOT EXISTS team_id UUID,
    ADD COLUMN IF NOT EXISTS consumption_unit VARCHAR(30);
ALTER TABLE public."fs-leads" ALTER COLUMN phone TYPE VARCHAR(20);

-- These ownership columns were absent in the legacy schema. They are filled
-- from the linked lead/customer when possible; unresolved historical rows are
-- left nullable and reported below instead of being assigned to a guessed user.
ALTER TABLE public."fs-sample_trials"
    ADD COLUMN IF NOT EXISTS user_id UUID,
    ADD COLUMN IF NOT EXISTS team_id UUID,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE public."fs-invoices"
    ADD COLUMN IF NOT EXISTS user_id UUID,
    ADD COLUMN IF NOT EXISTS team_id UUID,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE public."fs-payments"
    ADD COLUMN IF NOT EXISTS team_id UUID,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE public."fs-expense_claims"
    ADD COLUMN IF NOT EXISTS team_id UUID,
    ADD COLUMN IF NOT EXISTS rejection_reason TEXT,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE public."fs-complaints"
    ADD COLUMN IF NOT EXISTS team_id UUID,
    ADD COLUMN IF NOT EXISTS is_escalated BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS escalated_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS resolution_notes TEXT;
ALTER TABLE public."fs-market_intel"
    ADD COLUMN IF NOT EXISTS team_id UUID,
    ADD COLUMN IF NOT EXISTS price_comparison public.price_comparison,
    ADD COLUMN IF NOT EXISTS location_text VARCHAR(255);
ALTER TABLE public."fs-eod_reports"
    ADD COLUMN IF NOT EXISTS team_id UUID;

-- Delete retired QC accounts. Their linked rows are removed by the existing
-- foreign-key cascades, as approved. Remove their Supabase Auth identities too.
DELETE FROM auth.users au
USING public."fs-users" u
WHERE au.id = u.id AND u.role::TEXT = 'qc_team';

DELETE FROM public."fs-users"
WHERE role::TEXT = 'qc_team';

-- Convert remaining legacy role names to the current app roles.
UPDATE public."fs-users"
SET role = CASE role::TEXT
    WHEN 'sales_exec' THEN 'field_sales_executive'::public.user_role
    WHEN 'manager' THEN 'sales_supervisor'::public.user_role
    ELSE role
END
WHERE role::TEXT IN ('sales_exec', 'manager');

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public."fs-users"'::regclass
          AND conname = 'ck_fs_users_no_qc_role'
    ) THEN
        ALTER TABLE public."fs-users"
            ADD CONSTRAINT ck_fs_users_no_qc_role CHECK (role::TEXT <> 'qc_team');
    END IF;
END $$;

UPDATE public."fs-sample_trials" st
SET user_id = l.user_id
FROM public."fs-leads" l
WHERE st.user_id IS NULL AND st.lead_id = l.id;
UPDATE public."fs-sample_trials" st
SET user_id = c.assigned_user_id
FROM public."fs-customers" c
WHERE st.user_id IS NULL AND st.customer_id = c.id;
UPDATE public."fs-invoices" i
SET user_id = c.assigned_user_id
FROM public."fs-customers" c
WHERE i.user_id IS NULL AND i.customer_id = c.id;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public."fs-sample_trials" WHERE user_id IS NULL) THEN
        ALTER TABLE public."fs-sample_trials" ALTER COLUMN user_id SET NOT NULL;
    ELSE
        RAISE NOTICE 'Some fs-sample_trials rows have no linked lead/customer owner; user_id remains nullable. Review these rows before making it NOT NULL.';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public."fs-invoices" WHERE user_id IS NULL) THEN
        ALTER TABLE public."fs-invoices" ALTER COLUMN user_id SET NOT NULL;
    ELSE
        RAISE NOTICE 'Some fs-invoices rows have no assigned customer owner; user_id remains nullable. Review these rows before making it NOT NULL.';
    END IF;
END $$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public."fs-users" WHERE email IS NULL) THEN
        RAISE NOTICE 'Some existing users have no email. The migration preserves them; review before enforcing the new API email requirement.';
    END IF;
    IF EXISTS (SELECT 1 FROM public."fs-users" WHERE password_hash IS NULL) THEN
        RAISE NOTICE 'Some existing Supabase Auth users have no API password_hash. This SQL does not invent a password; those accounts need an API password reset/setup before using the custom API login.';
    END IF;
END $$;

-- Add any missing team/user foreign keys. Existing foreign keys follow their
-- tables through the rename and are left intact.
DO $$
DECLARE
    fk RECORD;
    fk_name TEXT;
BEGIN
    FOR fk IN
        SELECT * FROM (VALUES
            ('fs-users', 'team_id', 'fs-teams', 'SET NULL'),
            ('fs-customers', 'team_id', 'fs-teams', 'SET NULL'),
            ('fs-visits', 'team_id', 'fs-teams', 'SET NULL'),
            ('fs-follow_ups', 'team_id', 'fs-teams', 'SET NULL'),
            ('fs-leads', 'team_id', 'fs-teams', 'SET NULL'),
            ('fs-sample_trials', 'team_id', 'fs-teams', 'SET NULL'),
            ('fs-sample_trials', 'user_id', 'fs-users', 'CASCADE'),
            ('fs-invoices', 'team_id', 'fs-teams', 'SET NULL'),
            ('fs-invoices', 'user_id', 'fs-users', 'CASCADE'),
            ('fs-payments', 'team_id', 'fs-teams', 'SET NULL'),
            ('fs-expense_claims', 'team_id', 'fs-teams', 'SET NULL'),
            ('fs-complaints', 'team_id', 'fs-teams', 'SET NULL'),
            ('fs-market_intel', 'team_id', 'fs-teams', 'SET NULL'),
            ('fs-eod_reports', 'team_id', 'fs-teams', 'SET NULL'),
            ('fs-sales_targets', 'team_id', 'fs-teams', 'CASCADE'),
            ('fs-sales_targets', 'user_id', 'fs-users', 'CASCADE'),
            ('fs-sales_targets', 'created_by', 'fs-users', 'SET NULL'),
            ('fs-teams', 'supervisor_id', 'fs-users', 'SET NULL')
        ) AS x(table_name, column_name, ref_table, delete_action)
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_constraint c
            JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
            WHERE c.contype = 'f'
              AND c.conrelid = to_regclass(format('public.%I', fk.table_name))
              AND c.confrelid = to_regclass(format('public.%I', fk.ref_table))
              AND a.attname = fk.column_name
        ) THEN
            fk_name := 'fk_' || replace(fk.table_name, '-', '_') || '_' || fk.column_name;
            EXECUTE format(
                'ALTER TABLE public.%I ADD CONSTRAINT %I FOREIGN KEY (%I) REFERENCES public.%I(id) ON DELETE %s',
                fk.table_name, fk_name, fk.column_name, fk.ref_table, fk.delete_action
            );
        END IF;
    END LOOP;
END $$;

-- Recreate target indexes (legacy indexes retain their names and data).
CREATE INDEX IF NOT EXISTS ix_users_email ON public."fs-users"(email);
CREATE INDEX IF NOT EXISTS ix_users_team_id ON public."fs-users"(team_id);
CREATE INDEX IF NOT EXISTS ix_audit_logs_actor ON public."fs-audit_logs"(actor_user_id);
CREATE INDEX IF NOT EXISTS ix_audit_logs_action ON public."fs-audit_logs"(action);
CREATE INDEX IF NOT EXISTS ix_audit_logs_created_at ON public."fs-audit_logs"(created_at);
CREATE INDEX IF NOT EXISTS ix_customers_assigned_user ON public."fs-customers"(assigned_user_id);
CREATE INDEX IF NOT EXISTS ix_customers_team_id ON public."fs-customers"(team_id);
CREATE INDEX IF NOT EXISTS ix_visits_user_date ON public."fs-visits"(user_id, visit_date);
CREATE INDEX IF NOT EXISTS ix_visits_team_date ON public."fs-visits"(team_id, visit_date);
CREATE INDEX IF NOT EXISTS ix_leads_user_status ON public."fs-leads"(user_id, status);
CREATE INDEX IF NOT EXISTS ix_leads_team_status ON public."fs-leads"(team_id, status);
CREATE INDEX IF NOT EXISTS ix_payments_team_status ON public."fs-payments"(team_id, status, due_date);

-- Map new and old JWT role names to the legacy role values used by existing
-- RLS policies. The policy definitions themselves remain attached to tables.
CREATE OR REPLACE FUNCTION public.get_user_role()
RETURNS public.user_role AS $$
DECLARE
    raw_role TEXT;
    normalized_role TEXT;
    db_role public.user_role;
BEGIN
    raw_role := auth.jwt() -> 'user_metadata' ->> 'role';
    IF raw_role IS NOT NULL THEN
        normalized_role := LOWER(TRIM(raw_role));
        IF normalized_role IN ('sales_administrator', 'administrator', 'admin') THEN
            RETURN 'manager'::public.user_role;
        ELSIF normalized_role IN ('sales_supervisor', 'manager', 'regional manager')
              OR normalized_role LIKE '%manager%'
              OR normalized_role LIKE '%supervisor%' THEN
            RETURN 'manager'::public.user_role;
        ELSIF normalized_role IN ('qc_team', 'qc team') OR normalized_role LIKE '%qc%' THEN
            RETURN NULL;
        ELSIF normalized_role IN ('field_sales_executive', 'sales_exec', 'sales executive')
              OR normalized_role LIKE '%sales%' THEN
            RETURN 'sales_exec'::public.user_role;
        END IF;
    END IF;

    SELECT role INTO db_role FROM public."fs-users" WHERE id = auth.uid();
    IF db_role::TEXT IN ('sales_administrator', 'sales_supervisor', 'manager') THEN
        RETURN 'manager'::public.user_role;
    ELSIF db_role::TEXT IN ('field_sales_executive', 'sales_exec') THEN
        RETURN 'sales_exec'::public.user_role;
    END IF;
    RETURN COALESCE(db_role, 'sales_exec'::public.user_role);
END;
$$ LANGUAGE plpgsql SECURITY DEFINER;

-- Keep Supabase Auth sign-up provisioning pointed at the renamed physical table.
CREATE OR REPLACE FUNCTION public.handle_new_user()
RETURNS TRIGGER AS $$
DECLARE
    assigned_role public.user_role;
    raw_role TEXT;
    normalized_role TEXT;
BEGIN
    raw_role := COALESCE(new.raw_user_meta_data ->> 'role', 'field_sales_executive');
    normalized_role := LOWER(TRIM(raw_role));

    IF normalized_role IN ('qc_team', 'qc team') OR normalized_role LIKE '%qc%' THEN
        RAISE EXCEPTION 'QC team accounts are no longer supported';
    ELSIF normalized_role IN ('sales_administrator', 'administrator', 'admin') THEN
        assigned_role := 'sales_administrator'::public.user_role;
    ELSIF normalized_role IN ('sales_supervisor', 'manager', 'regional manager')
          OR normalized_role LIKE '%manager%'
          OR normalized_role LIKE '%supervisor%'
          OR normalized_role LIKE '%leadership%' THEN
        assigned_role := 'sales_supervisor'::public.user_role;
    ELSE
        assigned_role := 'field_sales_executive'::public.user_role;
    END IF;

    INSERT INTO public."fs-users" (id, name, email, mobile, role, territory_id, region, is_active)
    VALUES (
        new.id,
        COALESCE(new.raw_user_meta_data ->> 'name', new.raw_user_meta_data ->> 'full_name', SPLIT_PART(new.email, '@', 1), 'User'),
        new.email,
        COALESCE(NULLIF(TRIM(new.raw_user_meta_data ->> 'mobile'), ''), new.phone, SUBSTRING(REPLACE(new.id::text, '-', ''), 1, 15)),
        assigned_role,
        (new.raw_user_meta_data ->> 'territory_id')::uuid,
        new.raw_user_meta_data ->> 'region',
        TRUE
    )
    ON CONFLICT (id) DO UPDATE SET
        name = EXCLUDED.name,
        email = EXCLUDED.email,
        mobile = EXCLUDED.mobile,
        role = EXCLUDED.role,
        territory_id = EXCLUDED.territory_id,
        region = EXCLUDED.region;
    RETURN new;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER;

-- Rebuild policies that previously granted the retired QC role access.
DROP POLICY IF EXISTS "Customers SELECT policy" ON public."fs-customers";
CREATE POLICY "Customers SELECT policy" ON public."fs-customers"
FOR SELECT TO authenticated USING (
    public.get_user_role() = 'manager'
    OR (
        public.get_user_role() = 'sales_exec'
        AND (assigned_user_id = auth.uid() OR assigned_user_id IS NULL)
    )
);

DROP POLICY IF EXISTS "Complaints SELECT policy" ON public."fs-complaints";
CREATE POLICY "Complaints SELECT policy" ON public."fs-complaints"
FOR SELECT TO authenticated USING (
    public.get_user_role() = 'manager'
    OR (public.get_user_role() = 'sales_exec' AND user_id = auth.uid())
);

DROP POLICY IF EXISTS "Complaints ALL policy" ON public."fs-complaints";
CREATE POLICY "Complaints ALL policy" ON public."fs-complaints"
FOR ALL TO authenticated USING (
    public.get_user_role() = 'manager'
    OR (public.get_user_role() = 'sales_exec' AND user_id = auth.uid())
);

DROP POLICY IF EXISTS "Complaint media SELECT policy" ON public."fs-complaint_media";
CREATE POLICY "Complaint media SELECT policy" ON public."fs-complaint_media"
FOR SELECT TO authenticated USING (
    EXISTS (
        SELECT 1 FROM public."fs-complaints" comp
        WHERE comp.id = complaint_id
          AND (public.get_user_role() = 'manager' OR comp.user_id = auth.uid())
    )
);

DROP POLICY IF EXISTS "Complaint media INSERT policy" ON public."fs-complaint_media";
CREATE POLICY "Complaint media INSERT policy" ON public."fs-complaint_media"
FOR INSERT TO authenticated WITH CHECK (
    EXISTS (
        SELECT 1 FROM public."fs-complaints" comp
        WHERE comp.id = complaint_id
          AND (public.get_user_role() = 'manager' OR comp.user_id = auth.uid())
    )
);

-- Enable RLS on new system tables. Other Royal Threads policies remain attached
-- to renamed tables; QC-specific policy branches were removed above.
ALTER TABLE public."fs-teams" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."fs-audit_logs" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."fs-complaint_comments" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."fs-sales_targets" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."fs-sales_configs" ENABLE ROW LEVEL SECURITY;

-- Unprefixed, security-invoker views keep the current SQLAlchemy mappings
-- working while the underlying physical tables use the required fs- prefix.
DO $$
DECLARE
    mapping TEXT[][] := ARRAY[
        ARRAY['territories', 'fs-territories'],
        ARRAY['teams', 'fs-teams'],
        ARRAY['users', 'fs-users'],
        ARRAY['audit_logs', 'fs-audit_logs'],
        ARRAY['products', 'fs-products'],
        ARRAY['customers', 'fs-customers'],
        ARRAY['visits', 'fs-visits'],
        ARRAY['follow_ups', 'fs-follow_ups'],
        ARRAY['leads', 'fs-leads'],
        ARRAY['sample_trials', 'fs-sample_trials'],
        ARRAY['invoices', 'fs-invoices'],
        ARRAY['invoice_items', 'fs-invoice_items'],
        ARRAY['payments', 'fs-payments'],
        ARRAY['expense_claims', 'fs-expense_claims'],
        ARRAY['complaints', 'fs-complaints'],
        ARRAY['complaint_media', 'fs-complaint_media'],
        ARRAY['complaint_comments', 'fs-complaint_comments'],
        ARRAY['dealers', 'fs-dealers'],
        ARRAY['dealer_achievements', 'fs-dealer_achievements'],
        ARRAY['market_intel', 'fs-market_intel'],
        ARRAY['eod_reports', 'fs-eod_reports'],
        ARRAY['sales_targets', 'fs-sales_targets'],
        ARRAY['sales_configs', 'fs-sales_configs'],
        ARRAY['notifications', 'fs-notifications']
    ];
    pair TEXT[];
    old_kind TEXT;
BEGIN
    FOREACH pair SLICE 1 IN ARRAY mapping LOOP
        SELECT c.relkind::TEXT INTO old_kind
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = pair[1];

        IF old_kind IS NULL OR old_kind = 'v' THEN
            EXECUTE format(
                'CREATE OR REPLACE VIEW public.%I WITH (security_invoker = true) AS SELECT * FROM public.%I',
                pair[1], pair[2]
            );
        ELSE
            RAISE EXCEPTION 'public.% is occupied by a non-view relation. Resolve it before creating the compatibility view.', pair[1];
        END IF;
    END LOOP;
END $$;

GRANT SELECT, INSERT, UPDATE, DELETE ON
    public.territories, public.teams, public.users, public.audit_logs,
    public.products, public.customers, public.visits, public.follow_ups,
    public.leads, public.sample_trials, public.invoices, public.invoice_items,
    public.payments, public.expense_claims, public.complaints, public.complaint_media,
    public.complaint_comments, public.dealers, public.dealer_achievements,
    public.market_intel, public.eod_reports, public.sales_targets, public.sales_configs,
    public.notifications
TO authenticated, service_role;

COMMIT;
