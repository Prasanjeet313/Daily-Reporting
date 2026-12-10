-- Tubed Reporting — application schema (Supabase / Postgres)
-- Applied automatically on boot by app.db.init_schema(); safe to re-run.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ── organisations: one per paying customer ───────────────────────────────────
CREATE TABLE IF NOT EXISTS organisations (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name            TEXT        NOT NULL,
    slug            TEXT        NOT NULL UNIQUE,
    trial_ends_at   TIMESTAMPTZ,
    plan_code       TEXT,
    plan_ends_at    TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ── users: the admin (organisation account) and the employees they add ───────
CREATE TABLE IF NOT EXISTS users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id          UUID        NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    username        TEXT        NOT NULL,
    password_hash   TEXT        NOT NULL,
    role            TEXT        NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user')),
    full_name       TEXT        NOT NULL DEFAULT '',
    email           TEXT,
    features        TEXT[]      NOT NULL DEFAULT '{}',
    is_active       BOOLEAN     NOT NULL DEFAULT TRUE,
    last_login_at   TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (org_id, username)
);

-- usernames are unique per organisation; employees sign in with org + username
CREATE INDEX IF NOT EXISTS idx_users_org ON users(org_id);
CREATE INDEX IF NOT EXISTS idx_users_username ON users(lower(username));

-- 'superadmin' is the product owner: it outranks an organisation's own admin and
-- may set any organisation's trial and plan dates. Dropping and re-adding keeps
-- this file re-runnable, since a CHECK cannot be altered in place.
ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check;
ALTER TABLE users
    ADD CONSTRAINT users_role_check CHECK (role IN ('admin', 'user', 'superadmin'));

-- ── subscriptions: one row per successful payment (a ledger, not a state) ────
CREATE TABLE IF NOT EXISTS subscriptions (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id              UUID        NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    plan_code           TEXT        NOT NULL,
    status              TEXT        NOT NULL DEFAULT 'active',
    period_start        TIMESTAMPTZ NOT NULL,
    period_end          TIMESTAMPTZ NOT NULL,
    amount_paise        INTEGER     NOT NULL,
    currency            TEXT        NOT NULL DEFAULT 'INR',
    razorpay_order_id   TEXT UNIQUE,
    razorpay_payment_id TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_subscriptions_org ON subscriptions(org_id);

-- ── payments: written by razorpay_kit's store (see app/store.py) ─────────────
CREATE TABLE IF NOT EXISTS payments (
    id                  SERIAL PRIMARY KEY,
    user_id             TEXT        NOT NULL,
    razorpay_order_id   TEXT        NOT NULL UNIQUE,
    razorpay_payment_id TEXT,
    amount_paise        INTEGER     NOT NULL,
    currency            TEXT        NOT NULL DEFAULT 'INR',
    status              TEXT        NOT NULL DEFAULT 'created',
    purpose             TEXT        NOT NULL DEFAULT 'default',
    metadata            JSONB       NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    paid_at             TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_payments_user ON payments(user_id);

-- ╔══════════════════════════════════════════════════════════════════════════╗
-- ║  Saved reports: every day's / shift's record, who wrote it, and the      ║
-- ║  normalized rows the dashboards query.                                  ║
-- ╚══════════════════════════════════════════════════════════════════════════╝

-- ── persons: the master list, seeded from frontend/roster-config.js ──────────
-- emp_code is the real Employee ID already used in the roster config, so the
-- config file stays the source of truth for the forms while attendance and
-- manpower rows can still point at a person.
CREATE TABLE IF NOT EXISTS persons (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id      UUID        NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    emp_code    TEXT        NOT NULL,
    name        TEXT        NOT NULL,
    designation TEXT        NOT NULL DEFAULT '',
    section     TEXT        NOT NULL DEFAULT '',
    crew        TEXT        NOT NULL DEFAULT 'dvc',
    is_active   BOOLEAN     NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (org_id, emp_code)
);

CREATE INDEX IF NOT EXISTS idx_persons_org ON persons(org_id);
CREATE INDEX IF NOT EXISTS idx_persons_name ON persons(org_id, lower(name));

-- ── reports: one row per record key ──────────────────────────────────────────
--   attendance         date + shift (A/B/C/G.S)
--   shift_operations   date + shift (A/B/C)
--   shift_production   date + shift (A/B/C)
--   manpower           date + crew  (dvc / homeguards / drivers; no shift)
CREATE TABLE IF NOT EXISTS reports (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id      UUID        NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    kind        TEXT        NOT NULL CHECK (kind IN
                    ('attendance', 'manpower', 'shift_operations', 'shift_production')),
    report_date DATE        NOT NULL,
    shift       TEXT,
    crew        TEXT,
    data        JSONB       NOT NULL DEFAULT '{}'::jsonb,
    summary     JSONB       NOT NULL DEFAULT '{}'::jsonb,
    is_late     BOOLEAN     NOT NULL DEFAULT FALSE,
    version     INTEGER     NOT NULL DEFAULT 1,
    created_by  UUID        REFERENCES users(id) ON DELETE SET NULL,
    updated_by  UUID        REFERENCES users(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- one record per key; shift and crew are null for the kinds that do not use them
CREATE UNIQUE INDEX IF NOT EXISTS idx_reports_key ON reports
    (org_id, kind, report_date, COALESCE(shift, ''), COALESCE(crew, ''));
CREATE INDEX IF NOT EXISTS idx_reports_date ON reports(org_id, report_date DESC);
CREATE INDEX IF NOT EXISTS idx_reports_kind_date ON reports(org_id, kind, report_date DESC);
CREATE INDEX IF NOT EXISTS idx_reports_updated ON reports(org_id, updated_at DESC);

-- ── report_revisions: the audit trail — one row per save, never updated ──────
-- username is copied in so the trail still reads correctly if an account is
-- removed later.
CREATE TABLE IF NOT EXISTS report_revisions (
    id         BIGSERIAL PRIMARY KEY,
    report_id  UUID        NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    org_id     UUID        NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    user_id    UUID        REFERENCES users(id) ON DELETE SET NULL,
    username   TEXT        NOT NULL DEFAULT '',
    full_name  TEXT        NOT NULL DEFAULT '',
    action     TEXT        NOT NULL CHECK (action IN ('created', 'updated')),
    version    INTEGER     NOT NULL,
    changes    JSONB       NOT NULL DEFAULT '[]'::jsonb,
    data       JSONB       NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_revisions_report ON report_revisions(report_id, version DESC);
CREATE INDEX IF NOT EXISTS idx_revisions_org ON report_revisions(org_id, created_at DESC);

-- ── normalized rows: rebuilt from the snapshot on every save ─────────────────
-- These exist for the dashboards. The snapshot in reports.data stays the record
-- of what was submitted; history lives in report_revisions, never here.

CREATE TABLE IF NOT EXISTS attendance_entries (
    id          BIGSERIAL PRIMARY KEY,
    report_id   UUID NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    org_id      UUID NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    report_date DATE NOT NULL,
    shift       TEXT NOT NULL DEFAULT '',
    person_id   UUID REFERENCES persons(id) ON DELETE SET NULL,
    emp_code    TEXT NOT NULL DEFAULT '',
    person_name TEXT NOT NULL DEFAULT '',
    designation TEXT NOT NULL DEFAULT '',
    section     TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT '',
    reason      TEXT NOT NULL DEFAULT '',
    sort_order  INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_att_report ON attendance_entries(report_id);
CREATE INDEX IF NOT EXISTS idx_att_date ON attendance_entries(org_id, report_date);
CREATE INDEX IF NOT EXISTS idx_att_person ON attendance_entries(org_id, emp_code);
CREATE INDEX IF NOT EXISTS idx_att_status ON attendance_entries(org_id, status);

CREATE TABLE IF NOT EXISTS production_entries (
    id          BIGSERIAL PRIMARY KEY,
    report_id   UUID NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    org_id      UUID NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    report_date DATE NOT NULL,
    shift       TEXT NOT NULL DEFAULT '',
    origin      TEXT NOT NULL DEFAULT 'production_sheet',  -- or 'ops_sm'
    kind        TEXT NOT NULL DEFAULT '',                  -- SM | ROM
    seam        TEXT NOT NULL DEFAULT '',
    sector      TEXT NOT NULL DEFAULT '',
    trips       INTEGER NOT NULL DEFAULT 0,
    remarks     TEXT NOT NULL DEFAULT '',
    sort_order  INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_prod_report ON production_entries(report_id);
CREATE INDEX IF NOT EXISTS idx_prod_date ON production_entries(org_id, report_date);
CREATE INDEX IF NOT EXISTS idx_prod_seam ON production_entries(org_id, seam);

CREATE TABLE IF NOT EXISTS ops_rows (
    id           BIGSERIAL PRIMARY KEY,
    report_id    UUID NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    org_id       UUID NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    report_date  DATE NOT NULL,
    shift        TEXT NOT NULL DEFAULT '',
    section_no   INTEGER NOT NULL DEFAULT 0,
    section_name TEXT NOT NULL DEFAULT '',
    line_no      TEXT NOT NULL DEFAULT '',
    parameter    TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT '',
    metrics      TEXT NOT NULL DEFAULT '',
    remarks      TEXT NOT NULL DEFAULT '',
    sort_order   INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_ops_report ON ops_rows(report_id);
CREATE INDEX IF NOT EXISTS idx_ops_date ON ops_rows(org_id, report_date);

CREATE TABLE IF NOT EXISTS manpower_entries (
    id          BIGSERIAL PRIMARY KEY,
    report_id   UUID NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    org_id      UUID NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    report_date DATE NOT NULL,
    crew        TEXT NOT NULL DEFAULT '',
    location    TEXT NOT NULL DEFAULT '',
    shift       TEXT NOT NULL DEFAULT '',          -- A | B | C | G.S | OFF
    person_id   UUID REFERENCES persons(id) ON DELETE SET NULL,
    emp_code    TEXT NOT NULL DEFAULT '',
    person_name TEXT NOT NULL DEFAULT '',
    sort_order  INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_mp_report ON manpower_entries(report_id);
CREATE INDEX IF NOT EXISTS idx_mp_date ON manpower_entries(org_id, report_date);
CREATE INDEX IF NOT EXISTS idx_mp_crew ON manpower_entries(org_id, crew, report_date);

-- ── access_changes: every hand-made change to an organisation's access ───────
-- Trial and plan dates decide whether a customer can work, so a change to one
-- is never silent: who did it, what it was before, and why. Append-only.
CREATE TABLE IF NOT EXISTS access_changes (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id              UUID        NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    changed_by          UUID        REFERENCES users(id) ON DELETE SET NULL,
    -- copied so the trail survives the account being deleted
    changed_by_username TEXT        NOT NULL DEFAULT '',
    field               TEXT        NOT NULL,
    old_value           TEXT,
    new_value           TEXT,
    note                TEXT        NOT NULL DEFAULT '',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_access_changes_org
    ON access_changes(org_id, created_at DESC);
