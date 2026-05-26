-- Migration 002: Add jb_scraped_companies table + source column on jb_scraped_jobs

-- ─────────────────────────────────────────
-- Add source column to jobs (linkedin | wellfound)
-- ─────────────────────────────────────────
ALTER TABLE jb_scraped_jobs
    ADD COLUMN IF NOT EXISTS source TEXT DEFAULT 'linkedin';

-- Wellfound uses slug-based ID; make dedup key nullable so we can use
-- a generated key for Wellfound entries that have no LinkedIn job ID.
-- (linkedin_job_id UNIQUE already handles LI dedup; for Wellfound we
--  store the wellfound slug in linkedin_job_id with a "wf:" prefix)

-- ─────────────────────────────────────────
-- LinkedIn/company enrichment table
-- ─────────────────────────────────────────
CREATE TABLE IF NOT EXISTS jb_scraped_companies (
    id                  SERIAL PRIMARY KEY,

    -- Dedup key: LinkedIn company URL
    linkedin_url        TEXT UNIQUE,
    universal_name      TEXT,         -- slug e.g. "google"

    -- Core fields
    name                TEXT,
    description         TEXT,
    tagline             TEXT,
    industry            TEXT,
    company_type        TEXT,         -- Public | Private | Non-profit
    company_size        TEXT,         -- "10,001+ employees"
    employee_count      INT,
    founded_year        INT,

    -- Location
    headquarters        TEXT,
    locations           JSONB,        -- full locations array

    -- Brand
    website             TEXT,
    logo_url            TEXT,

    -- LinkedIn metrics
    follower_count      INT,

    -- Specialties & similar
    specialties         JSONB,        -- array of strings
    similar_pages       JSONB,        -- array of {name, link}

    -- Sample employees (preview, 3-4 public profiles)
    employees_preview   JSONB,

    -- Recent posts
    recent_posts        JSONB,

    -- Pipeline metadata
    scraped_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Full raw payload
    raw_data            JSONB,

    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_jb_scraped_companies_name       ON jb_scraped_companies (name);
CREATE INDEX IF NOT EXISTS idx_jb_scraped_companies_industry   ON jb_scraped_companies (industry);
CREATE INDEX IF NOT EXISTS idx_jb_scraped_companies_scraped_at ON jb_scraped_companies (scraped_at DESC);

DROP TRIGGER IF EXISTS jb_scraped_companies_updated_at ON jb_scraped_companies;
CREATE TRIGGER jb_scraped_companies_updated_at
    BEFORE UPDATE ON jb_scraped_companies
    FOR EACH ROW EXECUTE FUNCTION jb_set_updated_at();
